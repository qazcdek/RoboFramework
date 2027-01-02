"""시험이 도는 동안 한국투자증권의 진짜 서버로 나가려는 연결을 막는다. conftest가 파일 경로로 읽는다.

@doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
"""

import http.client
import socket
from collections.abc import Iterator
from contextlib import contextmanager

import pytest

BLOCKED = "koreainvestment.com"


class RealBrokerCallError(BaseException):
    """시험이 진짜 증권사 서버에 닿으려 했다. except Exception에 삼켜지지 않게 BaseException이다.

    @doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
    """


def _is_blocked(host: object) -> bool:
    text = host.decode("ascii", "replace") if isinstance(host, bytes) else host
    if not isinstance(text, str):
        return False
    text = text.rstrip(".").lower()
    return text == BLOCKED or text.endswith("." + BLOCKED)


@contextmanager
def no_real_kis() -> Iterator[list[str]]:
    """이름 찾기와 HTTP 연결에서 증권사 주소를 막고, 막은 주소를 적는다. 하나라도 있으면 끝에서도 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
    """
    tried: list[str] = []
    connect = http.client.HTTPConnection.connect

    def refuse(host: object) -> None:
        if _is_blocked(host):
            tried.append(str(host))
            raise RealBrokerCallError(f"a test tried to reach the real broker server {host}")

    def by_name(find):  # type: ignore[no-untyped-def]
        def guarded(host, *args, **kwargs):  # type: ignore[no-untyped-def]
            refuse(host)
            return find(host, *args, **kwargs)

        return guarded

    def by_address(open_):  # type: ignore[no-untyped-def]
        # 소켓에 이름을 그대로 주면 파이썬의 이름 찾기를 거치지 않고 C에서 찾는다.
        def guarded(self, address, *args):  # type: ignore[no-untyped-def]
            refuse(address[0] if isinstance(address, tuple) and address else None)
            return open_(self, address, *args)

        return guarded

    def guarded_connect(self) -> None:  # type: ignore[no-untyped-def]
        # 프록시를 거치면 이름 찾기에는 프록시의 이름만 보이므로 가려는 곳도 본다.
        refuse(self.host)
        refuse(getattr(self, "_tunnel_host", None))
        connect(self)

    with pytest.MonkeyPatch.context() as patch:
        for name in ("getaddrinfo", "gethostbyname", "gethostbyname_ex"):
            patch.setattr(socket, name, by_name(getattr(socket, name)))
        for name in ("connect", "connect_ex"):
            patch.setattr(socket.socket, name, by_address(getattr(socket.socket, name)))
        patch.setattr(http.client.HTTPConnection, "connect", guarded_connect)
        yield tried
    if tried:
        pytest.fail(f"a test tried to reach the real broker server: {sorted(set(tried))}")
