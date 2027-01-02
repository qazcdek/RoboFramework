"""한국투자증권 실시간 웹소켓 연결 roboframework.marketdata.kis_realtime을 가짜 웹소켓으로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import base64
import hashlib
import json
import logging
import socket
import struct
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

import roboframework.marketdata.kis_realtime as realtime
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError, UnsupportedRequestError
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.kis import KisApiError, KisEnvironment, KisIndexSeries
from roboframework.marketdata.kis import KisChangeSign
from roboframework.marketdata.kis_realtime import (
    IndexTick,
    KisRealtimeClient,
    OrderBook,
    RealtimeChannel,
    RealtimeLimitError,
    Trade,
    main,
    open_websocket,
)

KST = Market.KR.timezone
NOW = datetime(2026, 12, 24, 0, 37, 30, tzinfo=UTC)
APP_KEY = "PSrealkeyEXAMPLE0000000000000000000000"
APP_SECRET = "realsecretEXAMPLE+/000000000000000000000000000000"
APPROVAL = "a2585daf-8c09-4587-9fce-8ab893000001"
SECRETS = (APP_KEY, APP_SECRET, APPROVAL)
# 공식 문서의 응답 예(줄바꿈을 이음)다.
BOOK = (
    "005930^093730^0^71900^72000^72100^72200^72300^72400^72500^72600^72700^72800^71800^71700"
    "^71600^71500^71400^71300^71200^71100^71000^70900^91918^117942^92673^79708^106729^141988"
    "^176192^113906^134077^104229^95221^159371^220746^284657^212742^195370^182710^209747"
    "^376432^158171^1159362^2095167^0^0^0^0^525579^-72000^5^-100.00^3159115^0^8^0^0^0"
)
TRADE = (
    "005930^093354^71900^5^-100^-0.14^72023.83^72100^72400^71700^71900^71800^1^3052507"
    "^219853241700^5105^6937^1832^84.90^1366314^1159996^1^0.39^20.28^090020^5^-200^090820^5"
    "^-500^092619^2^200^20230612^20^N^65945^216924^1118750^2199206^0.05^2424142^125.92^0^^72100"
)
INDEX = (
    "0001^091240^2624.54^2^32.68^63952^1650684^439^10335^1.26^2615.72^2624.82^2610.00^23.86"
    "^2^32.96^2^18.14^2^0.92^1.27^0.70^0^670^72^177^0^0^0^19"
)
PING = '{"header":{"tr_id":"PINGPONG","datetime":"20261224093015"}}'


def _ack(tr_id: str, key: str, rt_cd: str = "0", msg: str = "SUBSCRIBE SUCCESS") -> str:
    return json.dumps(
        {
            "header": {"tr_id": tr_id, "tr_key": key, "encrypt": "N"},
            "body": {"rt_cd": rt_cd, "msg_cd": "OPSP0000" if rt_cd == "0" else "OPSP9999", "msg1": msg},
        }
    )


class FakeWebSocket:
    """받을 글을 차례로 주고 보낸 글을 남기는 가짜 웹소켓 연결.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, incoming: list[str | Exception] | None = None) -> None:
        self.incoming: list[str | Exception] = list(incoming or [])
        self.sent: list[str] = []
        self.closed = False
        self.fail_send = False

    def send_text(self, text: str) -> None:
        if self.fail_send:
            raise MarketDataError("broken pipe", kind=FailureKind.TRANSIENT)
        self.sent.append(text)

    def receive_text(self, timeout: float) -> str | None:
        if not self.incoming:
            return None
        item = self.incoming.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self) -> None:
        self.closed = True

    def registrations(self) -> list[tuple[str, str, str]]:
        found = []
        for text in self.sent:
            message = json.loads(text)
            if "body" in message and "input" in message["body"]:
                body = message["body"]["input"]
                found.append((message["header"]["tr_type"], body["tr_id"], body["tr_key"]))
        return found


class FakeServer:
    """접속키 발급(가짜 HTTP)과 웹소켓 열기(가짜 연결)를 흉내 낸다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.http_requests: list[HttpRequest] = []
        self.approvals: list[HttpResponse] = [
            HttpResponse(status=200, body=json.dumps({"approval_key": APPROVAL}).encode())
        ]
        self.sockets: list[FakeWebSocket] = [FakeWebSocket()]
        self.urls: list[str] = []
        self.connect_failures = 0

    def http(self, request: HttpRequest) -> HttpResponse:
        self.http_requests.append(request)
        return self.approvals.pop(0) if len(self.approvals) > 1 else self.approvals[0]

    def connect(self, url: str) -> FakeWebSocket:
        self.urls.append(url)
        if self.connect_failures:
            self.connect_failures -= 1
            raise MarketDataError("refused", kind=FailureKind.TRANSIENT)
        return self.sockets.pop(0) if len(self.sockets) > 1 else self.sockets[0]


@pytest.fixture
def server() -> FakeServer:
    """가짜 서버.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return FakeServer()


@pytest.fixture
def sleeps() -> list[float]:
    """가짜 sleep이 받은 기다린 시간.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return []


@pytest.fixture
def clock() -> list[datetime]:
    """클라이언트가 읽는 지금 시각.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return [NOW]


@pytest.fixture
def make_client(
    server: FakeServer, sleeps: list[float], clock: list[datetime]
) -> Callable[..., KisRealtimeClient]:
    """가짜 서버로 클라이언트를 만드는 함수.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def make(**overrides: object) -> KisRealtimeClient:
        arguments: dict[str, object] = {
            "app_key": APP_KEY,
            "app_secret": APP_SECRET,
            "http": server.http,
            "connect": server.connect,
            "clock": lambda: clock[0],
            "monotonic": lambda: 0.0,
            "sleep": sleeps.append,
        }
        arguments.update(overrides)
        return KisRealtimeClient(**arguments)  # type: ignore[arg-type]

    return make


def _connected(make_client: Callable[..., KisRealtimeClient], **overrides: object) -> KisRealtimeClient:
    client = make_client(**overrides)
    client.subscribe(RealtimeChannel.ORDER_BOOK, "005930")
    assert client.receive() == ()
    return client


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"app_key": ""}, ValueError),
        ({"environment": "LIVE"}, TypeError),
        ({"max_subscriptions": 42}, ValueError),
        ({"max_subscriptions": 0}, ValueError),
        ({"max_subscriptions": 1.0}, TypeError),
        ({"reconnect_wait": timedelta(seconds=-1)}, ValueError),
        ({"max_reconnect_wait": 60}, TypeError),
        ({"reconnect_wait": timedelta(seconds=61)}, ValueError),
        ({"connect": "ws"}, TypeError),
    ],
)
def test_constructor_checks_arguments(
    make_client: Callable[..., KisRealtimeClient], overrides: dict[str, object], error: type
) -> None:
    """만들기의 인자 검사. 키는 메시지에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#642-만들기
    """
    with pytest.raises(error) as raised:
        make_client(**overrides)
    for secret in SECRETS:
        assert secret not in str(raised.value)


def test_repr_and_from_env(server: FakeServer) -> None:
    """repr은 환경만 보이고, from_env는 환경에 맞는 이름으로 키를 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#642-만들기
    """
    names: list[str] = []

    def lookup(name: str) -> str:
        names.append(name)
        return APP_KEY if name.endswith("KEY") else APP_SECRET

    live = KisRealtimeClient.from_env(lookup=lookup, http=server.http, connect=server.connect)
    paper = KisRealtimeClient.from_env(environment=KisEnvironment.PAPER, lookup=lookup)
    assert repr(live) == "KisRealtimeClient(environment=LIVE)"
    assert paper.environment is KisEnvironment.PAPER
    assert names == ["KIS_APP_KEY", "KIS_APP_SECRET", "KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET"]
    with pytest.raises(MarketDataError, match="KIS_APP_KEY is not set") as raised:
        KisRealtimeClient.from_env(lookup={}.get)
    assert raised.value.kind is FailureKind.AUTH


def test_connect_issues_approval_and_registers(
    make_client: Callable[..., KisRealtimeClient], server: FakeServer
) -> None:
    """처음 받기는 접속키를 받아 실전 주소로 붙고 목록을 등록한다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    client = make_client()
    client.subscribe(RealtimeChannel.ORDER_BOOK, "005930")
    client.subscribe(RealtimeChannel.TRADE, "005930")
    client.subscribe(RealtimeChannel.INDEX, KisIndexSeries.KOSPI200)
    assert client.receive() == ()
    (approval,) = server.http_requests
    assert approval.url == "https://openapi.koreainvestment.com:9443/oauth2/Approval"
    assert json.loads(approval.body or b"") == {
        "grant_type": "client_credentials",
        "appkey": APP_KEY,
        "secretkey": APP_SECRET,
    }
    assert server.urls == ["ws://ops.koreainvestment.com:21000"]
    socket_ = server.sockets[0]
    assert socket_.registrations() == [
        ("1", "H0STASP0", "005930"),
        ("1", "H0STCNT0", "005930"),
        ("1", "H0UPCNT0", "2001"),
    ]
    header = json.loads(socket_.sent[0])["header"]
    assert header == {"approval_key": APPROVAL, "custtype": "P", "tr_type": "1", "content-type": "utf-8"}
    client.subscribe(RealtimeChannel.TRADE, "000660")
    client.unsubscribe(RealtimeChannel.ORDER_BOOK, "005930")
    client.unsubscribe(RealtimeChannel.ORDER_BOOK, "005930")
    client.subscribe(RealtimeChannel.TRADE, "000660")
    assert socket_.registrations()[3:] == [("1", "H0STCNT0", "000660"), ("2", "H0STASP0", "005930")]
    assert len(client.subscriptions) == 3


def test_paper_uses_paper_addresses_and_refuses_index(
    make_client: Callable[..., KisRealtimeClient], server: FakeServer
) -> None:
    """모의는 모의 주소를 쓰고 지수 등록은 붙기 전에 막는다.

    @doc: knowledge/semantic/design/Connectors.md#641-받는-시세와-받지-않는-것
    """
    client = make_client(environment=KisEnvironment.PAPER)
    with pytest.raises(UnsupportedRequestError):
        client.subscribe(RealtimeChannel.INDEX, KisIndexSeries.KOSPI)
    client.subscribe(RealtimeChannel.TRADE, "005930")
    client.receive()
    assert server.http_requests[0].url.startswith("https://openapivts.koreainvestment.com:29443/")
    assert server.urls == ["ws://ops.koreainvestment.com:31000"]


def test_only_quote_channels_exist() -> None:
    """받을 수 있는 TR은 호가, 체결, 지수 셋뿐이고 주문·체결통보 TR은 없다.

    @doc: knowledge/semantic/design/Connectors.md#641-받는-시세와-받지-않는-것
    """
    assert {c.value for c in RealtimeChannel} == {"H0STASP0", "H0STCNT0", "H0UPCNT0"}


@pytest.mark.parametrize(
    ("channel", "key", "error"),
    [
        (RealtimeChannel.TRADE, "5930", ValueError),
        (RealtimeChannel.TRADE, 5930, TypeError),
        (RealtimeChannel.TRADE, KisIndexSeries.KOSPI, TypeError),
        (RealtimeChannel.INDEX, "0001", TypeError),
        ("H0STCNT0", "005930", TypeError),
    ],
)
def test_subscribe_checks_keys(
    make_client: Callable[..., KisRealtimeClient], channel: Any, key: Any, error: type
) -> None:
    """등록 키의 검사.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    with pytest.raises(error):
        make_client().subscribe(channel, key)


def test_subscription_limit(make_client: Callable[..., KisRealtimeClient]) -> None:
    """등록 한도를 넘기려 하면 RealtimeLimitError이고 목록은 그대로다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    client = make_client()
    for number in range(41):
        client.subscribe(RealtimeChannel.TRADE, f"{number:06d}")
    with pytest.raises(RealtimeLimitError):
        client.subscribe(RealtimeChannel.ORDER_BOOK, "005930")
    assert len(client.subscriptions) == 41
    small = make_client(max_subscriptions=1)
    small.subscribe(RealtimeChannel.TRADE, "005930")
    with pytest.raises(RealtimeLimitError):
        small.subscribe(RealtimeChannel.ORDER_BOOK, "005930")


def test_pingpong_is_echoed(make_client: Callable[..., KisRealtimeClient], server: FakeServer) -> None:
    """PINGPONG은 받은 글 그대로 돌려보낸다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    client = _connected(make_client)
    server.sockets[0].incoming = [PING, _ack("H0STASP0", "005930")]
    assert client.receive() == ()
    assert client.receive() == ()
    assert server.sockets[0].sent[-1] == PING


def test_failed_registration_is_removed_and_raised(
    make_client: Callable[..., KisRealtimeClient], server: FakeServer
) -> None:
    """등록 실패 응답은 목록에서 빼고 KisApiError를 내며 연결은 그대로다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    client = _connected(make_client)
    server.sockets[0].incoming = [_ack("H0STASP0", "005930", rt_cd="1", msg=f"MAX SUBSCRIBE OVER {APPROVAL}")]
    with pytest.raises(KisApiError) as raised:
        client.receive()
    assert raised.value.code == "OPSP9999"
    assert APPROVAL not in str(raised.value)
    assert client.subscriptions == ()
    assert not server.sockets[0].closed


def test_order_book_fields(make_client: Callable[..., KisRealtimeClient], server: FakeServer) -> None:
    """호가는 10단계 매도·매수 호가와 잔량, 총잔량, 서울 시각을 Decimal로 준다.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    client = _connected(make_client)
    server.sockets[0].incoming = [f"0|H0STASP0|001|{BOOK}"]
    (book,) = client.receive()
    assert isinstance(book, OrderBook)
    assert book.symbol == "005930"
    assert book.at == datetime(2026, 12, 24, 9, 37, 30, tzinfo=KST)
    assert [level.price for level in book.asks] == [Decimal(71900 + 100 * i) for i in range(10)]
    assert [level.price for level in book.bids] == [Decimal(71800 - 100 * i) for i in range(10)]
    assert book.asks[0].quantity == Decimal(91918)
    assert book.bids[0].quantity == Decimal(95221)
    assert book.bids[9].quantity == Decimal(158171)
    assert (book.total_ask_quantity, book.total_bid_quantity) == (Decimal(1159362), Decimal(2095167))
    assert book.hour_class == "0"


def test_trade_fields_and_several_records(
    make_client: Callable[..., KisRealtimeClient], server: FakeServer
) -> None:
    """체결 여러 건이 한 메시지에 오면 건수로 나눠 모두 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    client = _connected(make_client)
    second = TRADE.replace("093354^71900", "093355^72000", 1)
    server.sockets[0].incoming = [f"0|H0STCNT0|002|{TRADE}^{second}"]
    first, later = client.receive()
    assert isinstance(first, Trade) and isinstance(later, Trade)
    assert first.at == datetime(2023, 6, 12, 9, 33, 54, tzinfo=KST)
    assert (first.price, first.change, first.volume, first.cumulative_volume) == (
        Decimal(71900),
        Decimal(-100),
        Decimal(1),
        Decimal(3052507),
    )
    assert (first.best_ask, first.best_bid, first.side) == (Decimal(71900), Decimal(71800), "1")
    assert later.price == Decimal(72000)
    assert later.at.second == 55


def test_index_fields(make_client: Callable[..., KisRealtimeClient], server: FakeServer) -> None:
    """지수 체결은 지수, 서울 시각, 값과 누적 거래량·대금을 준다.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    client = _connected(make_client)
    server.sockets[0].incoming = [f"0|H0UPCNT0|001|{INDEX}"]
    (tick,) = client.receive()
    assert tick == IndexTick(
        index=KisIndexSeries.KOSPI,
        at=datetime(2026, 12, 24, 9, 12, 40, tzinfo=KST),
        value=Decimal("2624.54"),
        change=Decimal("32.68"),
        cumulative_volume=Decimal(63952),
        cumulative_amount=Decimal(1650684),
    )


def test_encrypted_and_unknown_feeds_are_dropped(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """암호화된 시세와 모르는 TR은 경고만 남기고 버린다.

    @doc: knowledge/semantic/design/Connectors.md#641-받는-시세와-받지-않는-것
    """
    client = _connected(make_client)
    server.sockets[0].incoming = ["1|H0STCNI0|001|c2VjcmV0", "0|H0STVIC0|001|a^b"]
    with caplog.at_level(logging.WARNING):
        assert client.receive() == ()
        assert client.receive() == ()
    assert "encrypted" in caplog.text and "H0STVIC0" in caplog.text


@pytest.mark.parametrize(
    "text",
    [
        "0|H0STCNT0|001",
        "0|H0STCNT0|00x|" + TRADE,
        "0|H0STCNT0|002|" + TRADE,
        "0|H0UPCNT0|001|0001^091240^2624.54",
        "0|H0UPCNT0|001|" + INDEX.replace("2624.54", "N/A", 1),
        "0|H0UPCNT0|001|" + INDEX.replace("091240", "0912", 1),
        "0|H0UPCNT0|001|" + INDEX.replace("0001", "9999", 1),
        "0|H0STCNT0|001|" + TRADE.replace("20230612", "2023-06", 1),
        "not json",
    ],
)
def test_malformed_feeds(
    make_client: Callable[..., KisRealtimeClient], server: FakeServer, text: str
) -> None:
    """형식이 틀린 메시지는 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    client = _connected(make_client)
    server.sockets[0].incoming = [text]
    with pytest.raises(MarketDataError) as raised:
        client.receive()
    assert raised.value.kind is FailureKind.MALFORMED


def _ticking(
    make_client: Callable[..., KisRealtimeClient],
    sleeps: list[float],
    clock: list[datetime],
    **overrides: object,
) -> KisRealtimeClient:
    """가짜 sleep이 시계를 그만큼 흘려보내고, 접속키 발급 간격 기다림은 섞이지 않는 클라이언트."""
    ticks = iter(range(0, 10**9, 1000))

    def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock[0] += timedelta(seconds=seconds)

    client = make_client(monotonic=lambda: float(next(ticks)), sleep=sleep, **overrides)
    client.subscribe(RealtimeChannel.ORDER_BOOK, "005930")
    return client


def _drive(client: KisRealtimeClient, calls: int) -> list[str]:
    """receive를 정한 번 부르고 결과(ok 또는 예외 종류)를 모은다."""
    results = []
    for _ in range(calls):
        try:
            client.receive(timeout=1000)
        except MarketDataError as error:
            results.append(str(error.kind))
        else:
            results.append("ok")
    return results


def test_reconnects_and_resubscribes_after_drop(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """끊기면 그 받기가 실패를 내고, 다음 시도 때까지는 외부를 부르지 않으며, 그 뒤 다시 붙어 다시 등록한다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    first, second = FakeWebSocket(), FakeWebSocket()
    server.sockets = [first, second]
    client = _ticking(make_client, sleeps, clock)
    assert client.receive() == () and client.retry_at is None
    client.subscribe(RealtimeChannel.TRADE, "005930")
    first.incoming = [MarketDataError("closed", kind=FailureKind.TRANSIENT)]
    with pytest.raises(MarketDataError) as raised:
        client.receive()
    assert raised.value.kind is FailureKind.TRANSIENT
    assert "connection lost" in str(raised.value)
    assert first.closed and sleeps == []
    assert client.retry_at == clock[0] + timedelta(seconds=5)
    with pytest.raises(MarketDataError) as again:
        client.receive(timeout=1.0)
    assert again.value is raised.value
    assert sleeps == [1.0] and len(server.urls) == 1
    with pytest.raises(MarketDataError):
        client.receive(timeout=0)
    assert sleeps == [1.0, 0.0] and len(server.urls) == 1
    with pytest.raises(MarketDataError):
        client.receive(timeout=30)
    assert sleeps == [1.0, 0.0, 4.0]
    assert client.receive() == ()
    assert client.retry_at is None
    assert second.registrations() == [("1", "H0STASP0", "005930"), ("1", "H0STCNT0", "005930")]
    assert len(server.http_requests) == 1
    second.incoming = [f"0|H0STCNT0|001|{TRADE}"]
    assert isinstance(client.receive()[0], Trade)


def test_failed_reconnect_raises_then_retries(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """다시 붙기가 실패하면 TRANSIENT 오류이고, 더 긴 기다림 뒤의 받기가 다시 붙는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    first, second = FakeWebSocket(), FakeWebSocket()
    server.sockets = [first, second]
    client = _ticking(make_client, sleeps, clock)
    assert client.receive() == ()
    first.incoming = [MarketDataError("closed", kind=FailureKind.TRANSIENT)]
    server.connect_failures = 1
    assert _drive(client, 5) == ["TRANSIENT", "TRANSIENT", "TRANSIENT", "TRANSIENT", "ok"]
    assert sleeps == [5.0, 10.0]
    assert second.registrations() == [("1", "H0STASP0", "005930")]


_REFUSALS = {
    "302": HttpResponse(status=302, body=b"", headers={"Location": "https://example.invalid/x"}),
    "307": HttpResponse(status=307, body=b'{"approval_key": "redirected"}'),
    "403": HttpResponse(status=403, body=b'{"error_code": "EGW00103", "error_description": "bad"}'),
    "400": HttpResponse(status=400, body=b"not json"),
    "200": HttpResponse(status=200, body=b'{"rt_cd": "1"}'),
    "500": HttpResponse(status=500, body=b""),
}


@pytest.mark.parametrize("refusal", sorted(_REFUSALS))
def test_refused_approval_waits_longer_each_time(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
    refusal: str,
) -> None:
    """접속키 발급이 어떤 까닭으로든 거부되면 다음 시도 때를 정하고, 이어지면 두 배씩 늘려 한계에서 멈춘다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    server.approvals = [_REFUSALS[refusal]]
    client = _ticking(make_client, sleeps, clock)
    results = _drive(client, 16)
    assert "ok" not in results
    assert len(server.http_requests) == 8
    assert server.urls == []
    assert sleeps == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0, 60.0, 60.0]
    assert client.retry_at == clock[0]


def test_wait_never_blocks_longer_than_timeout(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """다음 시도 때까지 60초가 남아도 받기 한 번은 timeout만 쉬고 외부를 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    server.approvals = [_REFUSALS["403"]]
    client = _ticking(make_client, sleeps, clock, reconnect_wait=timedelta(seconds=60))
    with pytest.raises(KisApiError) as first:
        client.receive(timeout=1.0)
    retry_at = client.retry_at
    assert retry_at == clock[0] + timedelta(seconds=60)
    for _ in range(59):
        with pytest.raises(KisApiError) as again:
            client.receive(timeout=1.0)
        assert again.value is first.value
    assert sleeps == [1.0] * 59 and len(server.http_requests) == 1
    assert client.retry_at == retry_at
    with pytest.raises(KisApiError):
        client.receive(timeout=1.0)
    assert len(server.http_requests) == 1
    with pytest.raises(KisApiError):
        client.receive(timeout=1.0)
    assert len(server.http_requests) == 2


def test_failed_connect_backs_off_and_long_session_resets(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """접속이 이어서 실패하면 기다림이 늘고, 성공 답 뒤 1분 넘게 이어진 연결이 끊기면 처음 기다림부터 센다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    first, second = FakeWebSocket(), FakeWebSocket()
    server.sockets = [first, second]
    server.connect_failures = 3
    client = _ticking(make_client, sleeps, clock, max_reconnect_wait=timedelta(seconds=15))
    assert _drive(client, 7) == ["TRANSIENT"] * 6 + ["ok"]
    assert sleeps == [5.0, 10.0, 15.0]
    assert first.registrations() == [("1", "H0STASP0", "005930")]
    assert len(server.urls) == 4 and len(server.http_requests) == 1
    first.incoming = [_ack("H0STASP0", "005930")]
    assert client.receive() == ()
    clock[0] += timedelta(seconds=61)
    first.incoming = [MarketDataError("closed", kind=FailureKind.TRANSIENT)]
    with pytest.raises(MarketDataError):
        client.receive()
    assert client.retry_at == clock[0] + timedelta(seconds=5)


def test_flapping_connection_keeps_backing_off(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """붙어서 등록 성공 답까지 받고 곧 끊기는 일이 되풀이되면 기다림이 계속 는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    closed = MarketDataError("closed", kind=FailureKind.TRANSIENT)
    server.sockets = [FakeWebSocket([_ack("H0STASP0", "005930"), closed]) for _ in range(7)]
    client = _ticking(make_client, sleeps, clock)
    results = _drive(client, 4 * 6)
    assert results[:4] == ["ok", "ok", "TRANSIENT", "TRANSIENT"]
    assert sleeps == [5.0, 10.0, 20.0, 40.0, 60.0, 60.0]
    assert len(server.urls) == 6 and len(server.http_requests) == 1


def test_drop_then_refused_approval_keeps_backing_off(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """끊긴 뒤 접속키 다시 받기가 거부되어도 매번 기다리며, 기다림이 이어서 는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    first = FakeWebSocket()
    server.sockets = [first]
    client = _ticking(make_client, sleeps, clock)
    assert client.receive() == ()
    clock[0] += timedelta(hours=24)
    server.approvals = [_REFUSALS["302"]]
    first.incoming = [MarketDataError("closed", kind=FailureKind.TRANSIENT)]
    assert "ok" not in _drive(client, 5)
    assert sleeps == [5.0, 10.0]
    assert len(server.http_requests) == 3


def test_failed_subscription_send_schedules_retry(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """붙은 뒤 등록 요청을 보내다 끊기면 예외 없이 닫고 다음 시도 때를 정한다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    first = FakeWebSocket()
    server.sockets = [first]
    client = _ticking(make_client, sleeps, clock)
    assert client.receive() == ()
    first.fail_send = True
    client.subscribe(RealtimeChannel.TRADE, "005930")
    assert first.closed and client.retry_at == clock[0] + timedelta(seconds=5)
    with pytest.raises(MarketDataError):
        client.receive(timeout=1.0)
    assert len(server.urls) == 1


def test_approval_key_is_renewed_after_23_hours(
    make_client: Callable[..., KisRealtimeClient], server: FakeServer, clock: list[datetime]
) -> None:
    """23시간이 지난 접속키는 다시 붙을 때 새로 받는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    client = _connected(make_client)
    client.close()
    clock[0] = NOW + timedelta(hours=23, minutes=1)
    client.receive()
    assert len(server.http_requests) == 2


def test_approval_failure_hides_keys(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """접속키를 못 받으면 KisApiError이고 글과 로그에 키가 없다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    caplog.set_level(logging.DEBUG)
    body = {"error_code": "EGW00103", "error_description": f"bad appkey {APP_KEY}"}
    server.approvals = [HttpResponse(status=403, body=json.dumps(body).encode())]
    with pytest.raises(KisApiError) as raised:
        _connected(make_client)
    assert raised.value.kind is FailureKind.AUTH and raised.value.code == "EGW00103"
    for secret in SECRETS:
        assert secret not in str(raised.value)
        assert secret not in caplog.text


def test_logs_hide_secrets(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """받기와 다시 붙기의 로그에 키와 접속키가 없다.

    @doc: knowledge/semantic/design/Connectors.md#642-만들기
    """
    caplog.set_level(logging.DEBUG)
    client = _connected(make_client)
    server.sockets[0].incoming = [PING, f"0|H0STASP0|001|{BOOK}", MarketDataError("x", kind=FailureKind.TRANSIENT)]
    for _ in range(2):
        client.receive()
    with pytest.raises(MarketDataError):
        client.receive()
    assert "H0STASP0" in caplog.text
    for secret in SECRETS:
        assert secret not in caplog.text
        assert secret not in repr(client)


def test_receive_checks_timeout(make_client: Callable[..., KisRealtimeClient]) -> None:
    """받기의 기다리는 시간은 음수가 아닌 숫자다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    with pytest.raises(ValueError):
        make_client().receive(-1)


def _server_frame(opcode: int, payload: bytes) -> bytes:
    header = bytes([0x80 | opcode])
    if len(payload) < 126:
        return header + bytes([len(payload)]) + payload
    return header + bytes([126]) + struct.pack("!H", len(payload)) + payload


def _read_client_frame(sock: socket.socket) -> tuple[int, bytes]:
    def read(size: int) -> bytes:
        data = b""
        while len(data) < size:
            data += sock.recv(size - len(data))
        return data

    first, second = read(2)
    length = second & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", read(2))
    assert second & 0x80, "client frames must be masked"
    mask = read(4)
    payload = bytes(b ^ mask[i % 4] for i, b in enumerate(read(length)))
    return first & 0x0F, payload


def test_open_websocket_handshake_and_frames(monkeypatch: pytest.MonkeyPatch) -> None:
    """웹소켓은 핸드셰이크를 확인하고, 가린 글을 보내며, 핑에 퐁으로 답하고, 조각난 글을 잇는다.

    @doc: knowledge/semantic/design/Connectors.md#644-웹소켓
    """
    client_end, server_end = socket.socketpair()
    monkeypatch.setattr(realtime.socket, "create_connection", lambda address, timeout: client_end)
    received: dict[str, Any] = {}

    def serve() -> None:
        request = b""
        while b"\r\n\r\n" not in request:
            request += server_end.recv(4096)
        lines = request.decode().split("\r\n")
        received["request_line"] = lines[0]
        key = next(line.split(": ", 1)[1] for line in lines if line.startswith("Sec-WebSocket-Key"))
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        server_end.sendall(
            (
                "HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode()
            + _server_frame(0x9, b"hi")
            + bytes([0x01, 3])
            + b"abc"
            + bytes([0x80, 3])
            + b"def"
            + _server_frame(0x1, ("가" * 100).encode())
        )
        received["pong"] = _read_client_frame(server_end)
        received["text"] = _read_client_frame(server_end)
        server_end.sendall(_server_frame(0x8, b""))

    thread = threading.Thread(target=serve)
    thread.start()
    connection = open_websocket("ws://ops.example.test:21000")
    assert connection.receive_text(1.0) == "abcdef"
    assert connection.receive_text(1.0) == "가" * 100
    connection.send_text("hello")
    with pytest.raises(MarketDataError) as raised:
        connection.receive_text(1.0)
    assert raised.value.kind is FailureKind.TRANSIENT
    thread.join(5)
    connection.close()
    server_end.close()
    assert received["request_line"] == "GET / HTTP/1.1"
    assert received["pong"] == (0xA, b"hi")
    assert received["text"] == (0x1, b"hello")


def test_open_websocket_timeout_and_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    """시간 안에 온 글이 없으면 None, 101이 아닌 핸드셰이크는 MALFORMED, 연결 실패는 TRANSIENT다.

    @doc: knowledge/semantic/design/Connectors.md#644-웹소켓
    """
    client_end, server_end = socket.socketpair()
    monkeypatch.setattr(realtime.socket, "create_connection", lambda address, timeout: client_end)

    def accept_then_idle() -> None:
        request = b""
        while b"\r\n\r\n" not in request:
            request += server_end.recv(4096)
        key = request.decode().split("Sec-WebSocket-Key: ", 1)[1].split("\r\n", 1)[0]
        accept = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()
        server_end.sendall(f"HTTP/1.1 101 OK\r\nSec-WebSocket-Accept: {accept}\r\n\r\n".encode())

    thread = threading.Thread(target=accept_then_idle)
    thread.start()
    connection = open_websocket("ws://ops.example.test:21000/path")
    thread.join(5)
    assert connection.receive_text(0.05) is None
    connection.close()
    server_end.close()

    refused_client, refused_server = socket.socketpair()
    monkeypatch.setattr(realtime.socket, "create_connection", lambda address, timeout: refused_client)
    refused_server.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
    with pytest.raises(MarketDataError) as raised:
        open_websocket("ws://ops.example.test:21000")
    assert raised.value.kind is FailureKind.MALFORMED
    refused_server.close()

    def fail(address: object, timeout: float) -> socket.socket:
        raise ConnectionRefusedError("refused")

    monkeypatch.setattr(realtime.socket, "create_connection", fail)
    with pytest.raises(MarketDataError) as raised:
        open_websocket("ws://ops.example.test:21000")
    assert raised.value.kind is FailureKind.TRANSIENT
    with pytest.raises(ValueError):
        open_websocket("http://ops.example.test")


def test_watch_command_prints_events(
    server: FakeServer, capsys: pytest.CaptureFixture[str]
) -> None:
    """시험 명령은 호가와 체결을 등록하고 받은 사건을 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#646-시험-명령
    """
    server.sockets[0].incoming = [
        _ack("H0STASP0", "005930"),
        f"0|H0STASP0|001|{BOOK}",
        f"0|H0STCNT0|001|{TRADE}",
        f"0|H0UPCNT0|001|{INDEX}",
    ]
    keys = {"KIS_APP_KEY": APP_KEY, "KIS_APP_SECRET": APP_SECRET}
    argv = ["watch", "--symbol", "005930", "--seconds", "0.3", "--index", "KOSPI"]
    assert main(argv, lookup=keys.get, http=server.http, connect=server.connect) == 0
    output = capsys.readouterr().out
    assert "book 005930" in output and "trade 005930" in output and "index KOSPI" in output
    assert server.sockets[0].closed
    assert main(["watch", "--symbol", "005930", "--paper", "--index", "KOSPI"], lookup={
        "KIS_PAPER_APP_KEY": APP_KEY, "KIS_PAPER_APP_SECRET": APP_SECRET}.get) == 1
    assert "UnsupportedRequestError" in capsys.readouterr().err


def _trade_with(sign: str, halt: str | None) -> str:
    values = TRADE.split("^")
    values[3] = sign
    if halt is None:
        values = values[:34]
    else:
        values[35] = halt
    return "^".join(values)


@pytest.mark.parametrize(
    ("sign", "halt", "change_sign", "halted"),
    [
        ("1", "N", KisChangeSign.UPPER_LIMIT, False),
        ("2", "N", KisChangeSign.RISE, False),
        ("3", "N", KisChangeSign.FLAT, False),
        ("4", "N", KisChangeSign.LOWER_LIMIT, False),
        ("5", "Y", KisChangeSign.FALL, True),
        ("", "", None, None),
        ("9", "X", None, None),
        ("4", None, KisChangeSign.LOWER_LIMIT, None),
    ],
)
def test_trade_change_sign_and_halt(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sign: str,
    halt: str | None,
    change_sign: KisChangeSign | None,
    halted: bool | None,
) -> None:
    """체결의 전일 대비 부호와 거래정지 여부를 값마다 읽고, 비었거나 모르는 값이나 칸이 없으면 None이다.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    client = _connected(make_client)
    server.sockets[0].incoming = [f"0|H0STCNT0|001|{_trade_with(sign, halt)}"]
    (trade,) = client.receive()
    assert isinstance(trade, Trade)
    assert trade.change_sign is change_sign
    assert trade.halted is halted
    assert trade.price == Decimal(71900)


def test_trade_sample_and_old_records() -> None:
    """공식 예의 체결은 하락·정상 거래이고, 새 필드를 모르는 옛 자료로 만든 체결은 모름(None)이다.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    values = TRADE.split("^")
    assert (values[3], values[35]) == ("5", "N")
    old = Trade(
        symbol="005930",
        at=datetime(2023, 6, 12, 9, 33, 54, tzinfo=KST),
        price=Decimal(71900),
        change=Decimal(-100),
        volume=Decimal(1),
        cumulative_volume=Decimal(3052507),
        best_ask=Decimal(71900),
        best_bid=Decimal(71800),
        side="1",
    )
    assert (old.change_sign, old.halted) == (None, None)


def _approval_response(key: object) -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps({"approval_key": key}).encode())


@pytest.mark.parametrize(
    "key",
    [
        "short",
        "has space inside the key",
        "line\nbreak-0000",
        "키가한글로된값입니다",
        "x" * 513,
    ],
)
def test_malformed_approval_key_is_not_used(
    make_client: Callable[..., KisRealtimeClient], server: FakeServer, key: str
) -> None:
    """모양이 틀린 접속키는 쓰지도 남기지도 않고, 글에 값이 없다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    server.approvals = [_approval_response(key)]
    client = make_client()
    client.subscribe(RealtimeChannel.TRADE, "005930")
    with pytest.raises(KisApiError) as raised:
        client.receive()
    assert raised.value.kind is FailureKind.MALFORMED
    assert key not in str(raised.value)
    assert server.urls == []


def test_approval_key_is_renewed_when_the_clock_goes_back(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    clock: list[datetime],
) -> None:
    """남긴 접속키를 받은 때가 지금보다 뒤면(시계가 뒤로 감) 다시 쓰지 않고 새로 받는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    client = _connected(make_client)
    client.close()
    clock[0] = NOW - timedelta(minutes=5)
    client.receive()
    assert len(server.http_requests) == 2


def _refusal(key: str = "005930") -> str:
    return json.dumps(
        {
            "header": {"tr_id": "H0STASP0", "tr_key": key, "encrypt": "N"},
            "body": {
                "rt_cd": "1",
                "msg_cd": "OPSP0011",
                "msg1": f"invalid approval : {APPROVAL}",
            },
        }
    )


def _keys(count: int) -> list[str]:
    return [f"{index}" * 8 + "-key" for index in range(1, count + 1)]


def test_refused_approval_key_is_renewed_with_pauses_then_hourly_then_given_up(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """거절되면 등록을 지우지 않고 바로 한 번, 거듭이면 10분, 세 번 뒤에는 60분 뒤에 새로 받으며,
    키 열둘을 받으면 그만둔다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    caplog.set_level(logging.DEBUG)
    keys = [APPROVAL, *_keys(13)]
    server.approvals = [_approval_response(key) for key in keys]
    sockets = [FakeWebSocket([_refusal()]) for _ in range(14)]
    server.sockets = list(sockets)
    client = _ticking(make_client, sleeps, clock)
    assert client.receive() == ()
    with pytest.raises(KisApiError) as raised:
        client.receive()
    assert raised.value.kind is FailureKind.AUTH and raised.value.code == "OPSP0011"
    assert "again" not in str(raised.value)
    assert sockets[0].closed
    assert client.subscriptions == ((RealtimeChannel.ORDER_BOOK, "005930"),)
    # 첫 거절: 쉬지 않고 새 키를 받아 다시 붙고 다시 등록한다.
    assert client.retry_at == clock[0]
    assert client.receive() == ()
    assert len(server.http_requests) == 2 and sleeps == []
    assert json.loads(sockets[1].sent[0])["header"]["approval_key"] == keys[1]
    assert sockets[1].registrations() == [("1", "H0STASP0", "005930")]
    texts = [str(raised.value)]
    # 두 번째와 세 번째 거절은 10분, 그 뒤는 60분 동안 외부를 부르지 않고, 그 뒤 한 번 새로 받는다.
    for issued in range(2, 12):
        wait = timedelta(minutes=10 if issued < 4 else 60)
        with pytest.raises(KisApiError, match="refused again; a new one") as again:
            client.receive()
        texts.append(str(again.value))
        assert client.retry_at == clock[0] + wait
        clock[0] += wait - timedelta(minutes=1)
        with pytest.raises(KisApiError) as waiting:
            client.receive(timeout=1.0)
        assert waiting.value is again.value
        assert len(server.http_requests) == issued
        clock[0] = client.retry_at
        assert client.receive() == () and client.retry_at is None
        assert len(server.http_requests) == issued + 1
    # 열두 개를 받았으면 그만두고, 다음 때를 늘 앞에 둔다.
    with pytest.raises(KisApiError, match="refused again; not issuing another") as last:
        client.receive()
    texts.append(str(last.value))
    assert client.retry_at == clock[0] + timedelta(minutes=60)
    clock[0] += timedelta(hours=2)
    for _ in range(3):
        with pytest.raises(KisApiError) as repeated:
            client.receive(timeout=2.0)
        assert repeated.value is last.value
        assert sleeps[-1] == 2.0
        assert client.retry_at is not None and client.retry_at > clock[0]
    assert len(server.http_requests) == 12 and len(server.urls) == 12
    # 연결의 로그는 거절마다 한 줄이다.
    assert sum("approval key was" in record.getMessage() for record in caplog.records) == 12
    for secret in (*SECRETS, *keys):
        assert secret not in "".join(texts)
        assert secret not in caplog.text


def test_refusal_count_resets_only_after_a_lasting_connection(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """성공 답 하나로는 거절의 수를 되돌리지 않고, 1분 이상 이어진 뒤에만 되돌린다. 빠른 세 번은 되돌리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    server.approvals = [_approval_response(key) for key in _keys(5)]
    success = _ack("H0STASP0", "005930")
    server.sockets = [FakeWebSocket([success, _refusal()]) for _ in range(5)]
    client = _ticking(make_client, sleeps, clock)

    def refused_after(lasted: timedelta) -> timedelta:
        assert client.receive() == () and client.receive() == ()
        clock[0] += lasted
        with pytest.raises(KisApiError):
            client.receive()
        assert client.retry_at is not None
        return client.retry_at - clock[0]

    assert refused_after(timedelta(0)) == timedelta(0)
    # 성공 답을 받았어도 1분이 안 된 연결이면 거듭된 거절이다.
    assert refused_after(timedelta(seconds=59)) == timedelta(minutes=10)
    clock[0] += timedelta(minutes=10)
    # 1분 이어진 뒤면 다시 첫 거절이다.
    assert refused_after(timedelta(minutes=1)) == timedelta(0)
    # 그래도 빠른 세 번을 다 썼으면 60분을 쉰다.
    assert refused_after(timedelta(hours=1)) == timedelta(minutes=60)
    assert len(server.http_requests) == 4


def test_key_refused_until_0855_comes_back_within_an_hour(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """08:30부터 거절되고 08:55에 KIS가 나으면 09:50에 새 키로 돌아와 시세를 받는다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """

    def kst(hour: int, minute: int) -> datetime:
        return datetime(2026, 12, 28, hour, minute, tzinfo=KST).astimezone(UTC)

    server.approvals = [_approval_response(key) for key in _keys(9)]

    def connect(url: str) -> FakeWebSocket:
        server.urls.append(url)
        if clock[0] < kst(8, 55):
            return FakeWebSocket([_refusal()])
        return FakeWebSocket([_ack("H0STASP0", "005930"), f"0|H0STCNT0|001|{TRADE}"])

    clock[0] = kst(8, 30)
    client = _ticking(make_client, sleeps, clock, connect=connect)
    events: tuple[object, ...] = ()
    while not events and clock[0] < kst(12, 0):
        if client.retry_at is not None and clock[0] < client.retry_at:
            clock[0] = client.retry_at
        try:
            events = client.receive(timeout=0.0)
        except KisApiError:
            continue
    assert len(events) == 1
    assert clock[0] == kst(9, 50)
    assert len(server.http_requests) == 5 and client.retry_at is None


@pytest.mark.parametrize("honors_retry_at", [True, False])
def test_an_hour_of_four_successes_and_one_refusal(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
    caplog: pytest.LogCaptureFixture,
    honors_retry_at: bool,
) -> None:
    """넷은 성공하고 하나는 늘 거절되는 연결을 한 시간 돌려도 거절로 새로 받는 것은 세 번이다.

    retry_at을 따르는 쪽(수집기)이면 받기의 실패도 몇 번뿐이다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    symbols = ["005930", "000660", "035420", "051910", "005380"]
    server.approvals = [_approval_response(f"{index:08d}-key") for index in range(5000)]
    server.sockets = [
        FakeWebSocket([*(_ack("H0STASP0", symbol) for symbol in symbols[:4]), _refusal(symbols[4])])
        for _ in range(5000)
    ]
    client = _ticking(make_client, sleeps, clock)
    for symbol in symbols[1:]:
        client.subscribe(RealtimeChannel.ORDER_BOOK, symbol)
    caplog.set_level(logging.WARNING)
    errors = 0
    end = clock[0] + timedelta(hours=1)
    while clock[0] < end:
        if honors_retry_at and client.retry_at is not None and clock[0] < client.retry_at:
            clock[0] += timedelta(milliseconds=500)
            continue
        try:
            client.receive(timeout=0.5)
        except KisApiError:
            errors += 1
        clock[0] += timedelta(milliseconds=100)
    assert len(server.http_requests) == 4 and len(server.urls) == 4
    # 연결의 로그는 거절마다 하나다(부르는 쪽이 자주 불러도 늘지 않는다).
    assert len(caplog.records) == 4
    if honors_retry_at:
        assert errors <= 8
    assert len(client.subscriptions) == 5


@pytest.mark.parametrize(
    ("code", "refused"),
    [("OPSP0011", True), (None, True), ("", True), ("OPSP8996", False), ("OPSP0002", False)],
)
def test_refusal_text_counts_only_without_another_code(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    code: str | None,
    refused: bool,
) -> None:
    """msg_cd가 다른 값으로 있으면 글에 invalid approval이 있어도 보통의 등록 실패다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """
    message = json.loads(_refusal())
    message["body"]["msg_cd"] = code
    server.sockets = [FakeWebSocket([json.dumps(message)])]
    client = _connected(make_client)
    with pytest.raises(KisApiError) as raised:
        client.receive()
    assert (raised.value.kind is FailureKind.AUTH) is refused
    assert server.sockets[0].closed is refused
    assert bool(client.subscriptions) is refused
    assert APPROVAL not in str(raised.value)


def test_a_day_with_late_open_drop_and_close(
    make_client: Callable[..., KisRealtimeClient],
    server: FakeServer,
    sleeps: list[float],
    clock: list[datetime],
) -> None:
    """가짜 서버로 하루를 흉내 낸다: 장 전 접속, 늦은 답, 두 번 등록, 41개 한도, 늦게 여는 날, 장중 끊김, 15:30 마감.

    연결이 알려 주는 것(끊긴 때의 예외, retry_at, 다시 붙은 뒤의 첫 시세 시각)으로 빠진 구간을 알 수 있는지 본다.
    빠진 구간을 날의 기록에 적는 것은 수집기의 일이다(Data.md).

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """

    def kst(hour: int, minute: int, second: int = 0) -> datetime:
        return datetime(2026, 11, 19, hour, minute, second, tzinfo=KST).astimezone(UTC)

    def trade_at(clock_text: str) -> str:
        values = TRADE.split("^")
        values[1], values[33] = clock_text, "20261119"
        return f"0|H0STCNT0|001|{'^'.join(values)}"

    morning, afternoon = FakeWebSocket(), FakeWebSocket()
    server.sockets = [morning, afternoon]
    clock[0] = kst(8, 30)
    client = make_client(monotonic=lambda: 0.0, sleep=sleeps.append)
    for number in range(40):
        client.subscribe(RealtimeChannel.TRADE, f"{number:06d}")
    # 장 시작 전에 붙어도 등록만 하고 시세는 없다.
    assert client.receive() == ()
    assert len(morning.registrations()) == 40
    assert client.receive(timeout=1.0) == ()
    # 두 번 등록은 한 번만 보내고, 41번째는 되고 42번째는 한도다.
    client.subscribe(RealtimeChannel.TRADE, "000001")
    client.subscribe(RealtimeChannel.ORDER_BOOK, "005930")
    with pytest.raises(RealtimeLimitError):
        client.subscribe(RealtimeChannel.ORDER_BOOK, "000660")
    assert len(morning.registrations()) == 41
    # 늦은 답: 한동안 아무것도 오지 않다가 등록 성공이 온다.
    morning.incoming = [_ack("H0STCNT0", "000001")]
    clock[0] = kst(9, 30)
    assert client.receive() == ()
    # 수능일처럼 10시에 여는 날: 첫 체결이 10:00에 온다.
    morning.incoming = [trade_at("100000"), trade_at("105959")]
    clock[0] = kst(10, 0)
    assert [event.at for event in client.receive()] == [
        datetime(2026, 11, 19, 10, 0, tzinfo=KST)
    ]
    assert [event.at for event in client.receive()] == [
        datetime(2026, 11, 19, 10, 59, 59, tzinfo=KST)
    ]
    # 11시에 끊긴다: 그 받기가 실패를 내고, 다음 시도 때까지 외부를 부르지 않는다.
    clock[0] = kst(11, 0)
    morning.incoming = [MarketDataError("closed", kind=FailureKind.TRANSIENT)]
    with pytest.raises(MarketDataError):
        client.receive()
    assert client.retry_at == kst(11, 0, 5)
    clock[0] = kst(11, 0, 6)
    assert client.receive() == ()
    assert len(afternoon.registrations()) == 41
    assert len(server.http_requests) == 1
    # 다시 붙은 뒤의 첫 체결 시각으로 11:00~11:00:06의 빈 구간을 안다.
    afternoon.incoming = [trade_at("110010"), trade_at("153000")]
    assert client.receive()[0].at == datetime(2026, 11, 19, 11, 0, 10, tzinfo=KST)
    clock[0] = kst(15, 30)
    assert client.receive()[0].at == datetime(2026, 11, 19, 15, 30, tzinfo=KST)
    # 15:30 마감 뒤에는 시세가 오지 않아도 실패가 아니다.
    clock[0] = kst(15, 40)
    assert client.receive() == () and client.retry_at is None


def test_open_websocket_gives_up_on_a_dripping_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    """핸드셰이크의 답이 한 바이트씩 끝없이 와도 정한 시간에 TRANSIENT로 끝난다.

    @doc: knowledge/semantic/design/Connectors.md#644-웹소켓
    """
    client_end, server_end = socket.socketpair()
    monkeypatch.setattr(realtime.socket, "create_connection", lambda address, timeout: client_end)
    monkeypatch.setattr(realtime, "_HANDSHAKE_TIMEOUT", 0.3)
    stop = threading.Event()

    def drip() -> None:
        while not stop.wait(0.02):
            try:
                server_end.sendall(b"H")
            except OSError:
                return

    thread = threading.Thread(target=drip)
    thread.start()
    started = time.monotonic()
    try:
        with pytest.raises(MarketDataError) as raised:
            open_websocket("ws://ops.example.test:21000")
        assert time.monotonic() - started < 3
    finally:
        stop.set()
        thread.join(5)
        server_end.close()
    assert raised.value.kind is FailureKind.TRANSIENT
