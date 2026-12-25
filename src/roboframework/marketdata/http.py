"""시장 데이터 구현들이 함께 쓰는 HTTP 요청·응답과 생성자 인자 검사.

@doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
"""

import http.client
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from roboframework.marketdata.source import FailureKind, MarketDataError, malformed_error

_HTTP_TIMEOUT_SECONDS = 30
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


_OPENER = urllib.request.build_opener(_NoRedirect)


def open_without_redirects(request: urllib.request.Request, timeout: float) -> http.client.HTTPResponse:
    """redirect를 따라가지 않고 요청을 연다. 3xx와 4xx·5xx는 urllib.error.HTTPError로 낸다.

    모든 연결(llm 포함)이 이 함수로만 urllib 요청을 연다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    return _OPENER.open(request, timeout=timeout)  # type: ignore[no-any-return]


def urllib_http(request: HttpRequest) -> HttpResponse:
    """urllib로 요청을 보낸다. 3xx를 따라가지 않고, 3xx와 HTTP 오류 상태도 응답으로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    outgoing = urllib.request.Request(
        request.url, data=request.body, headers=dict(request.headers), method=request.method
    )
    try:
        try:
            with open_without_redirects(outgoing, _HTTP_TIMEOUT_SECONDS) as response:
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
    except _NETWORK_ERRORS as error:
        path = urllib.parse.urlsplit(request.url).path
        raise MarketDataError(
            f"{request.method} {path} failed: {error}", kind=FailureKind.TRANSIENT
        ) from error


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
