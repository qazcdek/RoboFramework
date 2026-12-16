"""시장 데이터 구현이 함께 쓰는 roboframework.marketdata.http를 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import io
import urllib.error
import urllib.request

import pytest

from roboframework.marketdata import MarketDataError
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    require_callable,
    require_secret,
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


def test_urllib_http_wraps_network_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """연결 실패는 MarketDataError로 감싼다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    def urlopen(request: urllib.request.Request, timeout: float) -> object:
        raise urllib.error.URLError("unreachable")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    with pytest.raises(MarketDataError):
        urllib_http(HttpRequest(method="GET", url="https://example.invalid/a"))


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
