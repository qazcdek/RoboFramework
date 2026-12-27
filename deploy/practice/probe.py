"""연습의 네트워크 안에서 나가는 길, 이름, 인증서를 본다. 표준 라이브러리만 쓰고, 진짜 증권사를 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
"""

import json
import socket
import ssl
import sys
import threading
from pathlib import Path

PORTS = {"openapi.koreainvestment.com": 9443, "api.telegram.org": 443}
# 문서용으로 비워 둔 주소(RFC 5737, RFC 3849). 아무의 것도 아니다.
_NOWHERE = ("203.0.113.1", "2001:db8::1")
_SECONDS = 3.0


def way_out() -> list[str]:
    """밖으로 나가는 길이 있으면 그 까닭.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    found = []
    routes = [line.split() for line in Path("/proc/net/route").read_text().splitlines()[1:]]
    if any(route[1] == "00000000" for route in routes):
        found.append("밖으로 가는 기본 길이 있다")
    for address in _NOWHERE:
        try:
            socket.create_connection((address, 443), timeout=_SECONDS).close()
        except TimeoutError:
            found.append(f"{address}로 가는 연결이 바로 끊기지 않는다(나가는 길이 있을 수 있다)")
        except OSError:
            continue
        else:
            found.append(f"{address}에 연결되었다")
    return found


def names(expected: dict[str, str]) -> list[str]:
    """두 이름이 가짜 서버의 주소 하나로만 풀리지 않으면 그 까닭.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    found = []
    for name, address in expected.items():
        try:
            seen = {item[4][0] for item in socket.getaddrinfo(name, PORTS[name], type=socket.SOCK_STREAM)}
        except OSError as error:
            found.append(f"{name}을 찾을 수 없다: {type(error).__name__}")
            continue
        if seen != {address}:
            found.append(f"{name}이 가짜 서버가 아닌 곳을 가리킨다")
    return found


def _greet(address: tuple[str, int], name: str) -> str | None:
    """엔진이 쓰는 것과 같은 기본 설정으로 인사만 한다. 요청은 보내지 않는다."""
    try:
        with socket.create_connection(address, timeout=_SECONDS) as plain:
            with ssl.create_default_context().wrap_socket(plain, server_hostname=name):
                return None
    except OSError as error:  # ssl.SSLError도 여기에 든다
        return type(error).__name__


def certificates(stranger: Path) -> list[str]:
    """연습의 발급 기관 하나만 믿지 않으면 그 까닭. stranger는 믿지 않아야 하는 같은 이름의 인증서와 개인 키의 폴더다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    found = []
    trusted = [dict(item[0] for item in each["subject"]) for each in ssl.create_default_context().get_ca_certs()]
    if [item.get("commonName") for item in trusted] != ["RoboFramework practice only"]:
        found.append(f"믿는 발급 기관이 연습의 것 하나가 아니다({len(trusted)}개)")
    for name, port in PORTS.items():
        if (problem := _greet((name, port), name)) is not None:
            found.append(f"가짜 {name}과 인사하지 못했다: {problem}")
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(stranger / "practice-server.pem", stranger / "practice-server.key")
    with socket.create_server(("127.0.0.1", 0)) as listener:

        def answer() -> None:
            try:
                plain, _ = listener.accept()
                server.wrap_socket(plain, server_side=True).close()
            except OSError:
                return

        threading.Thread(target=answer, daemon=True).start()
        problem = _greet(("127.0.0.1", listener.getsockname()[1]), next(iter(PORTS)))
    if problem != "SSLCertVerificationError":
        found.append("가짜가 아닌 인증서를 거절하지 않는다")
    return found


def main(argv: list[str]) -> int:
    """`probe.py <증권사의 주소> <텔레그램의 주소>`. 본 것을 JSON 한 줄로 찍고, 하나라도 틀리면 1이다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    problems = [*way_out(), *names(dict(zip(PORTS, argv, strict=True))), *certificates(Path("/stranger"))]
    print(json.dumps({"problems": problems}, ensure_ascii=False))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
