"""시장 데이터 구현들이 함께 쓰는 HTTP 요청·응답과 생성자 인자 검사.

@doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
"""

import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field

from roboframework.marketdata.source import MarketDataError

_HTTP_TIMEOUT_SECONDS = 30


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


def urllib_http(request: HttpRequest) -> HttpResponse:
    """urllib로 요청을 보낸다. HTTP 오류 상태도 응답으로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    outgoing = urllib.request.Request(
        request.url, data=request.body, headers=dict(request.headers), method=request.method
    )
    try:
        with urllib.request.urlopen(outgoing, timeout=_HTTP_TIMEOUT_SECONDS) as response:
            return HttpResponse(status=response.status, body=response.read())
    except urllib.error.HTTPError as error:
        with error:
            return HttpResponse(status=error.code, body=error.read())
    except OSError as error:
        path = urllib.parse.urlsplit(request.url).path
        raise MarketDataError(f"{request.method} {path} failed: {error}") from error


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
