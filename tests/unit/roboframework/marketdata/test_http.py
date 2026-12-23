"""시장 데이터 구현이 함께 쓰는 roboframework.marketdata.http를 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import http.client
import io
import urllib.error
import urllib.request

import pytest

from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    http_failure_kind,
    require_callable,
    require_secret,
    send_request,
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

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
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

    monkeypatch.setattr(urllib.request, "urlopen", lambda request, timeout: Response())
    response = urllib_http(HttpRequest(method="GET", url="https://example.invalid/a"))
    assert response.headers == {"tr_cont": "M"}

    def failing(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.HTTPError(request.full_url, 500, "error", headers, io.BytesIO(b"{}"))

    monkeypatch.setattr(urllib.request, "urlopen", failing)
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

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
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

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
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
