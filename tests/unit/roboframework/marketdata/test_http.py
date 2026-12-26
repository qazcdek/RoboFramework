"""시장 데이터 구현이 함께 쓰는 roboframework.marketdata.http를 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import contextlib
import errno
import gzip
import http.client
import io
import logging
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator

import pytest

import roboframework.marketdata.http as http_module
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    http_failure_kind,
    require_callable,
    require_secret,
    send_request,
    stoppable_http,
    urllib_http,
)


def test_urllib_http_returns_error_status(monkeypatch: pytest.MonkeyPatch) -> None:
    """기본 HTTP 구현은 HTTP 오류 상태를 응답으로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    def urlopen(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(
            request.full_url, 500, "error", None, io.BytesIO(b'{"rt_cd":"1"}')
        )  # type: ignore[arg-type]

    monkeypatch.setattr(http_module, "open_without_redirects", urlopen)
    response = urllib_http(HttpRequest(method="GET", url="https://example.invalid/a"))
    assert response == HttpResponse(status=500, body=b'{"rt_cd":"1"}')


def test_urllib_http_returns_lowercase_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    """기본 HTTP 구현은 성공과 오류 상태 모두 응답 헤더를 소문자 이름으로 담는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    headers = http.client.HTTPMessage()
    headers["TR_CONT"] = "M"

    class Response(io.BytesIO):
        status = 200

        def __init__(self) -> None:
            super().__init__(b"{}")
            self.headers = headers

    monkeypatch.setattr(http_module, "open_without_redirects", lambda request, timeout: Response())
    response = urllib_http(HttpRequest(method="GET", url="https://example.invalid/a"))
    assert response.headers == {"tr_cont": "M"}

    def failing(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(request.full_url, 500, "error", headers, io.BytesIO(b"{}"))

    monkeypatch.setattr(http_module, "open_without_redirects", failing)
    response = urllib_http(HttpRequest(method="GET", url="https://example.invalid/a"))
    assert (response.status, response.headers) == (500, {"tr_cont": "M"})


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.URLError("unreachable"),
        TimeoutError("timed out"),
        http.client.IncompleteRead(b"part"),
    ],
)
def test_urllib_http_wraps_network_failure(
    monkeypatch: pytest.MonkeyPatch, failure: Exception
) -> None:
    """연결 실패, 시간 초과, 받다가 끊긴 응답은 종류가 TRANSIENT인 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    def urlopen(request: urllib.request.Request, timeout: float) -> object:
        raise failure

    monkeypatch.setattr(http_module, "open_without_redirects", urlopen)
    with pytest.raises(MarketDataError) as caught:
        urllib_http(HttpRequest(method="GET", url="https://example.invalid/a"))
    assert caught.value.kind is FailureKind.TRANSIENT


def test_urllib_http_wraps_failure_while_reading_error_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 오류 응답의 본문을 받다가 끊겨도 TRANSIENT다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    class Broken(io.BytesIO):
        def read(self, *args: object) -> bytes:
            raise ConnectionResetError("reset")

    def urlopen(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(
            request.full_url, 500, "error", None, Broken()
        )  # type: ignore[arg-type]

    monkeypatch.setattr(http_module, "open_without_redirects", urlopen)
    with pytest.raises(MarketDataError) as caught:
        urllib_http(HttpRequest(method="GET", url="https://example.invalid/a"))
    assert caught.value.kind is FailureKind.TRANSIENT


@pytest.mark.parametrize(
    ("failure", "kind", "code", "shown"),
    [
        (TimeoutError("SECRET late"), FailureKind.TRANSIENT, None, "*** late"),
        (http.client.BadStatusLine("SECRET"), FailureKind.TRANSIENT, None, "***"),
        (
            MarketDataError("SECRET full", kind=FailureKind.STORAGE, code="7"),
            FailureKind.STORAGE,
            "7",
            "*** full",
        ),
        (ValueError("SECRET header"), FailureKind.UNKNOWN, None, "ValueError"),
    ],
)
def test_send_request_gives_every_failure_a_kind_and_hides_keys(
    failure: Exception, kind: FailureKind, code: str | None, shown: str
) -> None:
    """HTTP 함수의 예외마다 종류를 정하고, 키를 가리고, 원인 예외를 잇지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    def fail(request: HttpRequest) -> HttpResponse:
        raise failure

    with pytest.raises(MarketDataError) as caught:
        send_request(
            fail,
            HttpRequest(method="GET", url="https://example.invalid/a"),
            label="prices",
            hide=lambda text: text.replace("SECRET", "***"),
        )
    error = caught.value
    assert (error.kind, error.code) == (kind, code)
    assert shown in str(error) and "SECRET" not in str(error)
    assert error.__cause__ is None and error.__context__ is None


def test_send_request_returns_only_http_responses() -> None:
    """HttpResponse는 그대로 돌려주고 다른 값은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    request = HttpRequest(method="GET", url="https://example.invalid/a")
    response = HttpResponse(status=500, body=b"")
    assert send_request(lambda _: response, request, label="x", hide=str) is response
    with pytest.raises(MarketDataError) as caught:
        send_request(
            lambda _: "body",  # type: ignore[arg-type, return-value]
            request,
            label="x",
            hide=str,
        )
    assert caught.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (200, FailureKind.MALFORMED),
        (400, FailureKind.UNKNOWN),
        (401, FailureKind.AUTH),
        (403, FailureKind.AUTH),
        (429, FailureKind.RATE_LIMIT),
        (500, FailureKind.TRANSIENT),
        (503, FailureKind.TRANSIENT),
    ],
)
def test_http_failure_kind(status: int, kind: FailureKind) -> None:
    """응답 코드가 없는 실패는 HTTP 상태로 종류를 정한다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """
    assert http_failure_kind(status) is kind


@pytest.mark.parametrize(("value", "error"), [(None, TypeError), ("", ValueError)])
def test_require_secret_rejects_missing_values(value: object, error: type[Exception]) -> None:
    """문자열이 아니거나 빈 키는 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    with pytest.raises(error):
        require_secret(value, "key")


def test_require_secret_hides_the_value() -> None:
    """키 검사의 예외 메시지에 값이 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    assert require_secret("SECRET", "key") == "SECRET"
    with pytest.raises(ValueError) as caught:
        require_secret(" SECRET", "key")
    assert "SECRET" not in str(caught.value)


def test_require_callable() -> None:
    """None과 부를 수 있는 값만 받는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    assert require_callable(None, "http") is None
    assert require_callable(len, "http") is len
    with pytest.raises(TypeError):
        require_callable("len", "http")


REDIRECTS = (301, 302, 303, 307, 308)
_SECRET = "SECRET-KEY-must-not-travel-0001"


def test_urllib_http_does_not_follow_redirects_to_another_server() -> None:
    """301·302·303·307·308을 GET과 POST로 받아도 따라가지 않고, 둘째 서버는 요청을 하나도 받지 않는다.

    로컬 서버 둘(127.0.0.1)만 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    import http.server
    import threading

    seen: list[str] = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.headers.get("appkey") or "")
            self.send_response(200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        do_POST = do_GET

        def log_message(self, *args: object) -> None:
            return

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)
    location = f"http://localhost:{target.server_port}/stolen?crtfc_key={_SECRET}"
    status_box = [302]

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", 0)))
            self.send_response(status_box[0])
            self.send_header("Location", location)
            self.send_header("content-length", "0")
            self.end_headers()

        do_POST = do_GET

        def log_message(self, *args: object) -> None:
            return

    redirector = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    for server in (target, redirector):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for status in REDIRECTS:
            status_box[0] = status
            for method, body in (("GET", None), ("POST", b"{}")):
                response = urllib_http(
                    HttpRequest(
                        method=method,
                        url=f"http://127.0.0.1:{redirector.server_port}/api",
                        headers={"appkey": _SECRET, "content-type": "application/json"},
                        body=body,
                    )
                )
                assert response.status == status
                assert response.headers["location"] == location
        assert seen == []
    finally:
        for server in (target, redirector):
            server.shutdown()
            server.server_close()


@pytest.mark.parametrize("status", REDIRECTS)
def test_send_request_fails_on_redirect_without_location(
    status: int, caplog: pytest.LogCaptureFixture
) -> None:
    """send_request는 3xx를 성공으로 돌려주지 않고 UNKNOWN으로 낸다. Location의 주소는 글과 로그에 없다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    response = HttpResponse(
        status=status, body=b"", headers={"location": f"https://elsewhere.example/x?k={_SECRET}"}
    )
    with pytest.raises(MarketDataError) as raised:
        send_request(lambda request: response, HttpRequest(method="GET", url="https://a/b"), label="list", hide=lambda t: t)
    assert raised.value.kind is FailureKind.UNKNOWN
    assert str(raised.value) == f"list request was redirected (HTTP {status}); not followed"
    assert "elsewhere" not in caplog.text and _SECRET not in caplog.text


class DripServer:
    """정한 조각들을 간격을 두고 보내는 로컬 서버(127.0.0.1). 받은 요청과 끊긴 것을 적는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.pieces: list[bytes] = []
        self.gap = 0.0
        self.received: list[bytes] = []
        self.cut_off = threading.Event()
        self._closing = threading.Event()
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._listener.getsockname()[1]}"
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            with client:
                if self._closing.is_set():
                    return
                try:
                    data = client.recv(65536)
                    if not data:
                        continue
                    self.received.append(data)
                    for piece in self.pieces:
                        client.sendall(piece)
                        if self._closing.wait(self.gap):
                            return
                except OSError:
                    self.cut_off.set()

    def close(self) -> None:
        self._closing.set()
        # 스스로 붙어 accept를 깨운다. macOS는 듣는 소켓의 shutdown에 ENOTCONN을 내고, close만으로는 accept가 깨지 않을 수 있다.
        with contextlib.suppress(OSError), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as wake:
            wake.settimeout(1)
            wake.connect(self._listener.getsockname())
        self._thread.join(5)
        self._listener.close()
        assert not self._thread.is_alive()


@pytest.fixture
def server() -> Iterator[DripServer]:
    """느리게 답하는 로컬 서버.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    drip = DripServer()
    yield drip
    drip.close()


@pytest.mark.parametrize("used", [False, True], ids=["idle", "after a request"])
def test_drip_server_ends_without_shutdown_of_the_listener(monkeypatch: pytest.MonkeyPatch, used: bool) -> None:
    """듣는 소켓의 shutdown이 ENOTCONN을 내는 macOS에서도 가짜 서버의 스레드가 곧 끝난다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def refuse(sock: socket.socket, how: int) -> None:
        raise OSError(errno.ENOTCONN, "Socket is not connected")

    monkeypatch.setattr(socket.socket, "shutdown", refuse)
    drip = DripServer()
    if used:
        with socket.create_connection(drip._listener.getsockname(), timeout=5) as client:
            client.sendall(b"GET / HTTP/1.1\r\n\r\n")
            while not drip.received:
                time.sleep(0.01)
    started = time.monotonic()
    drip.close()
    assert time.monotonic() - started < 1
    assert not drip._thread.is_alive()


def _workers() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name == "urllib-http"]


def _wait(done: Callable[[], bool]) -> bool:
    end = time.monotonic() + 5
    while not done() and time.monotonic() < end:
        time.sleep(0.01)
    return done()


_HEAD = b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n"


@pytest.mark.parametrize(
    "pieces",
    [
        [b"HTTP/1.1 200 OK\r\nX-Slow: ", *[b"a"] * 1000],
        [_HEAD, *[b"a"] * 1000],
        [b"HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n\r\n", *[b"\x1f"] * 1000],
        [b"HTTP/1.1 500 Oops\r\nContent-Length: 1000\r\n\r\n", *[b"a"] * 1000],
        [b""] * 1000,
    ],
    ids=["slow header", "slow body", "slow gzip body", "slow error body", "silent"],
)
def test_total_limit_ends_an_answer_that_keeps_dripping(
    server: DripServer, pieces: list[bytes], caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    """조금씩 계속 와도 전체 한도에서 TRANSIENT로 끝나고, 연결을 끊어 스레드가 남지 않으며, 키가 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    caplog.set_level(logging.DEBUG)
    server.pieces, server.gap = pieces, 0.02
    request = HttpRequest(
        method="GET", url=f"{server.url}/api/list.json?crtfc_key={_SECRET}", total_seconds=0.3
    )
    started = time.monotonic()
    with pytest.raises(MarketDataError) as caught:
        send_request(urllib_http, request, label="list.json", hide=lambda text: text)
    assert time.monotonic() - started < 3
    error = caught.value
    assert error.kind is FailureKind.TRANSIENT and error.code is None
    # 아무것도 오지 않으면 소켓의 제한 시간과 전체 한도가 같은 때라 어느 쪽이 먼저 끝내도 된다.
    assert "within 0.3 s" in str(error) or (not any(pieces) and "timed out" in str(error))
    assert _wait(lambda: not _workers())
    if any(pieces):
        assert _wait(server.cut_off.is_set)
    output = capfd.readouterr()
    assert _SECRET not in str(error) + caplog.text + output.out + output.err


def test_slow_but_finishing_and_compressed_answers_are_whole(server: DripServer) -> None:
    """한도 안에 끝나는 느린 답은 끊기지 않고, 압축된 본문은 받은 바이트 그대로다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    body = gzip.compress(b"x" * 100_000)
    head = (
        "HTTP/1.1 200 OK\r\nContent-Encoding: gzip\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    ).encode()
    half = len(body) // 2
    server.pieces, server.gap = [head[:20], head[20:], body[:half], body[half:]], 0.05
    response = urllib_http(HttpRequest(method="GET", url=f"{server.url}/a", total_seconds=20))
    assert (response.status, response.headers["content-encoding"]) == (200, "gzip")
    assert response.body == body
    # 끝난 요청의 스레드는 남지 않는다.
    assert _wait(lambda: not _workers())


def test_connection_made_after_the_limit_sends_nothing(
    server: DripServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """이름 찾기나 연결이 한도를 넘기면, 뒤늦게 이어져도 요청(주문 등)을 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    real = socket.create_connection
    connected = threading.Event()

    def late(*args: object, **kwargs: object) -> socket.socket:
        time.sleep(0.4)
        sock = real(*args, **kwargs)  # type: ignore[arg-type]
        connected.set()
        return sock

    monkeypatch.setattr(socket, "create_connection", late)
    server.pieces = [_HEAD]
    request = HttpRequest(method="POST", url=f"{server.url}/order", body=b"buy", total_seconds=0.1)
    started = time.monotonic()
    with pytest.raises(MarketDataError) as caught:
        urllib_http(request)
    assert time.monotonic() - started < 0.35
    assert caught.value.kind is FailureKind.TRANSIENT
    assert connected.wait(5) and _wait(lambda: not _workers())
    assert server.received == []


def test_other_failures_come_back_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    """스레드 안의 다른 예외는 그대로 부른 쪽에 온다. 요청의 처음 한도는 60초다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    def broken(request: urllib.request.Request, timeout: float) -> object:
        raise ValueError("bad header")

    monkeypatch.setattr(http_module, "open_without_redirects", broken)
    request = HttpRequest(method="GET", url="https://example.invalid/a")
    assert request.total_seconds == 60
    with pytest.raises(ValueError, match="bad header"):
        urllib_http(request)


_CHILD = """
import signal, sys, threading
from roboframework.marketdata.http import HttpRequest, send_request, stoppable_http
stop = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop.set())
print("ready", flush=True)
request = HttpRequest(method="GET", url=sys.argv[1], total_seconds=300)
for _ in range(2):  # 멈춤을 모르고 다시 불러도 보내지 않는다.
    try:
        send_request(stoppable_http(stop.is_set), request, label="big", hide=lambda text: text)
    except Exception as error:
        print(error.kind, error.code, error, flush=True)
"""


def test_sigterm_ends_a_process_receiving_a_slow_body(server: DripServer) -> None:
    """느린 본문을 받는 중 SIGTERM이 표시만 해도 곧 연결을 끊고 끝난다. 요청은 한 번만 나간다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    server.pieces, server.gap = [_HEAD, *[b"a"] * 900], 0.05
    child = subprocess.Popen([sys.executable, "-c", _CHILD, f"{server.url}/big?key={_SECRET}"], stdout=subprocess.PIPE, text=True)
    try:
        assert _wait(lambda: bool(server.received))
        time.sleep(0.2)
        started = time.monotonic()
        child.send_signal(signal.SIGTERM)
        output, _ = child.communicate(timeout=20)
        assert time.monotonic() - started < 5
    finally:
        child.kill()
        child.wait()
    assert child.returncode == 0
    ready, first, second = output.splitlines()
    assert first == "TRANSIENT stopped big request failed: GET /big failed: stopped while waiting for the answer"
    assert second == "TRANSIENT stopped big request failed: GET /big failed: stopping; the request was not sent"
    assert server.cut_off.wait(5) and len(server.received) == 1


def test_stoppable_http_is_the_same_until_told_to_stop(server: DripServer) -> None:
    """멈추라고 하지 않으면 답과 전체 한도가 urllib_http와 같다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    http_function = stoppable_http(lambda: False)
    server.pieces, server.gap = [b"HTTP/1.1 200 OK\r\nContent-Length: 4\r\n\r\n", b"ab", b"cd"], 0.3
    request = HttpRequest(method="GET", url=f"{server.url}/a", total_seconds=20)
    assert http_function(request) == urllib_http(request)
    server.pieces, server.gap = [_HEAD, *[b"a"] * 900], 0.02
    slow = HttpRequest(method="GET", url=f"{server.url}/a", total_seconds=0.4)
    texts = []
    for function in (http_function, urllib_http):
        with pytest.raises(MarketDataError) as caught:
            function(slow)
        assert caught.value.code is None and caught.value.kind is FailureKind.TRANSIENT
        texts.append(str(caught.value))
    assert texts[0] == texts[1] == "GET /a failed: no complete answer within 0.4 s"
    assert _wait(lambda: not _workers())
    with pytest.raises(TypeError):
        stoppable_http(True)  # type: ignore[arg-type]


def test_an_order_is_sent_once(server: DripServer) -> None:
    """답이 끊기거나 한도를 넘어도 요청은 한 번만 나간다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    for pieces, total in (([], 20.0), ([_HEAD, *[b"a"] * 900], 0.3)):
        server.received.clear()
        server.pieces, server.gap = pieces, 0.02
        with pytest.raises(MarketDataError):
            urllib_http(HttpRequest(method="POST", url=f"{server.url}/order", body=b"buy", total_seconds=total))
        time.sleep(0.2)
        assert len(server.received) == 1
