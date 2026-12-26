"""시장 데이터 구현들이 함께 쓰는 HTTP 요청·응답과 생성자 인자 검사.

@doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
"""

import contextlib
import http.client
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from roboframework.marketdata.source import FailureKind, MarketDataError, malformed_error

# 연결과 읽기 한 번의 제한 시간. 1바이트만 와도 다시 세므로 전체 한도가 따로 있다.
_HTTP_TIMEOUT_SECONDS = 30
# 요청 하나(이름 찾기부터 본문을 다 받을 때까지)의 전체 한도와, 큰 파일이나 큰 목록을 받는 요청의 한도.
# @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
TOTAL_SECONDS = 60.0
# @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
LARGE_TOTAL_SECONDS = 300.0
_NETWORK_ERRORS = (OSError, http.client.HTTPException)


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpRequest:
    """보낼 HTTP 요청. 헤더와 본문에 키와 토큰이 있으므로 repr에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    body: bytes | None = field(default=None, repr=False)
    total_seconds: float = field(default=TOTAL_SECONDS, repr=False)


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpResponse:
    """받은 HTTP 응답. 본문에 토큰이 있을 수 있으므로 repr에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    status: int
    body: bytes = field(repr=False)
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib은 3xx를 따라가며 머리(키와 토큰 포함)를 다른 호스트에도 그대로 보낸다. 따라가지 않는다.
    def redirect_request(self, *args: object, **kwargs: object) -> None:
        return None


class _Lifeline:
    """요청 하나가 연 소켓. 한도가 지나면 끊고, 그 뒤에 이어진 연결은 쓰지 못하게 한다."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cut = False
        self._sockets: list[socket.socket] = []

    def hold(self, sock: socket.socket) -> None:
        with self._lock:
            if self._cut:
                raise TimeoutError("connected after the request was given up")
            self._sockets.append(sock)

    def cut(self) -> None:
        with self._lock:
            self._cut = True
            for sock in self._sockets:
                # SSLSocket.shutdown은 읽는 중인 다른 스레드의 TLS 상태를 지우므로 바탕 소켓만 끊는다.
                with contextlib.suppress(OSError):
                    socket.socket.shutdown(sock, socket.SHUT_RDWR)


class _HeldRequest(urllib.request.Request):
    lifeline: _Lifeline


class _HoldConnections:
    # 요청에 lifeline이 있으면 연결된 소켓을 알려, 다른 스레드가 끊을 수 있게 한다.
    def do_open(self, http_class: Callable[..., http.client.HTTPConnection], req: object, **options: object) -> object:
        lifeline = getattr(req, "lifeline", None)
        if lifeline is None:
            return super().do_open(http_class, req, **options)  # type: ignore[misc]

        def make(*args: object, **kwargs: object) -> http.client.HTTPConnection:
            connection = http_class(*args, **kwargs)
            connect = connection.connect

            def connect_and_hold() -> None:
                connect()
                lifeline.hold(connection.sock)

            connection.connect = connect_and_hold  # type: ignore[method-assign]
            return connection

        return super().do_open(make, req, **options)  # type: ignore[misc]


class _HTTPHandler(_HoldConnections, urllib.request.HTTPHandler):
    pass


class _HTTPSHandler(_HoldConnections, urllib.request.HTTPSHandler):
    pass


_OPENER = urllib.request.build_opener(_NoRedirect, _HTTPHandler, _HTTPSHandler)


def open_without_redirects(request: urllib.request.Request, timeout: float) -> http.client.HTTPResponse:
    """redirect를 따라가지 않고 요청을 연다. 3xx와 4xx·5xx는 urllib.error.HTTPError로 낸다.

    모든 연결(llm 포함)이 이 함수로만 urllib 요청을 연다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    return _OPENER.open(request, timeout=timeout)  # type: ignore[no-any-return]


def urllib_http(request: HttpRequest) -> HttpResponse:
    """urllib로 요청을 보낸다. 3xx를 따라가지 않고, 3xx와 HTTP 오류 상태도 응답으로 돌려준다.

    이름 찾기부터 본문을 다 받을 때까지가 request.total_seconds를 넘으면 연결 실패와 같은 TRANSIENT다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    try:
        return _within_total(request)
    except _NETWORK_ERRORS as error:
        path = urllib.parse.urlsplit(request.url).path
        raise MarketDataError(
            f"{request.method} {path} failed: {error}", kind=FailureKind.TRANSIENT
        ) from error


def _within_total(request: HttpRequest) -> HttpResponse:
    """따로 도는 스레드에서 요청하고 한도까지만 기다린다. 넘으면 연결을 끊고 TimeoutError다."""
    lifeline = _Lifeline()
    box: list[HttpResponse | BaseException] = []

    def run() -> None:
        try:
            box.append(_exchange(request, lifeline))
        except BaseException as error:  # 부른 쪽 스레드에서 그대로 다시 낸다.
            box.append(error)

    worker = threading.Thread(target=run, name="urllib-http", daemon=True)
    worker.start()
    done: list[HttpResponse | BaseException] = []
    try:
        worker.join(request.total_seconds)
        # 한 번만 정한다. 끊은 뒤에 끝난 것처럼 온 본문은 잘린 것일 수 있어 쓰지 않는다.
        done = box[:]
    finally:
        # 한도를 넘었거나 기다리다 멈춤(KeyboardInterrupt 등)이 왔다.
        if not done:
            lifeline.cut()
    if not done:
        raise TimeoutError(f"no complete answer within {request.total_seconds:g} s")
    result = done[0]
    if isinstance(result, BaseException):
        raise result
    return result


def _exchange(request: HttpRequest, lifeline: _Lifeline) -> HttpResponse:
    outgoing = _HeldRequest(
        request.url, data=request.body, headers=dict(request.headers), method=request.method
    )
    outgoing.lifeline = lifeline
    timeout = min(_HTTP_TIMEOUT_SECONDS, request.total_seconds)
    try:
        with open_without_redirects(outgoing, timeout) as response:
            return HttpResponse(
                status=response.status,
                body=response.read(),
                headers=_lower_headers(response.headers),
            )
    except urllib.error.HTTPError as error:
        with error:
            return HttpResponse(
                status=error.code, body=error.read(), headers=_lower_headers(error.headers)
            )


def _lower_headers(headers: object) -> dict[str, str]:
    items = getattr(headers, "items", None)
    if items is None:
        return {}
    return {str(name).lower(): str(value) for name, value in items()}


def send_request(
    http: Callable[[HttpRequest], HttpResponse],
    request: HttpRequest,
    *,
    label: str,
    hide: Callable[[str], str],
) -> HttpResponse:
    """HTTP 함수를 부르고 모든 실패를 종류가 있는 MarketDataError로 바꾼다. 글의 키는 hide로 가린다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    code = None
    try:
        response = http(request)
    except MarketDataError as error:
        kind = error.kind
        code = None if error.code is None else hide(error.code)
        problem = hide(str(error))
    except _NETWORK_ERRORS as error:
        kind = FailureKind.TRANSIENT
        problem = hide(f"{type(error).__name__}: {error}")
    except Exception as error:
        # 키가 이스케이프된 모양으로 들어 있으면 가릴 수 없으므로 글을 넣지 않는다.
        kind = FailureKind.UNKNOWN
        problem = type(error).__name__
    else:
        if not isinstance(response, HttpResponse):
            raise malformed_error(f"http returned {type(response).__name__}, not HttpResponse")
        if 300 <= response.status < 400:
            # 따라가지 않은 redirect. Location에는 키가 들어 있을 수 있어 글에 넣지 않는다.
            # 성공도 일시적 실패도 아니므로 UNKNOWN이다(주문이면 결과를 모르는 실패로 다뤄진다).
            raise MarketDataError(
                f"{label} request was redirected (HTTP {response.status}); not followed",
                kind=FailureKind.UNKNOWN,
            )
        return response
    # 원인 예외의 글에 키가 있을 수 있다. except 안에서 내면 __context__로 남는다.
    raise MarketDataError(f"{label} request failed: {problem}", kind=kind, code=code)


def http_failure_kind(status: int) -> FailureKind:
    """응답 코드가 없는 실패의 종류를 HTTP 상태로 정한다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """
    if status >= 500:
        return FailureKind.TRANSIENT
    if status in (401, 403):
        return FailureKind.AUTH
    if status == 429:
        return FailureKind.RATE_LIMIT
    if status == 200:
        return FailureKind.MALFORMED
    return FailureKind.UNKNOWN


def require_secret(value: object, name: str) -> str:
    """비지 않은 키 문자열인지 검사한다. 메시지에 값을 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    # require_text는 잘못된 값을 메시지에 넣으므로 키에는 쓰지 않는다.
    if not isinstance(value, str):
        raise TypeError(f"{name} must be str, got {type(value).__name__}")
    if not value or value != value.strip():
        raise ValueError(f"{name} must be non-empty without surrounding spaces")
    return value


def require_callable[T](value: T | None, name: str) -> T | None:
    """None이거나 부를 수 있는 값인지 검사하고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    if value is not None and not callable(value):
        raise TypeError(f"{name} must be callable, got {type(value).__name__}")
    return value
