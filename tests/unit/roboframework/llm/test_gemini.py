"""Gemini 구현 roboframework.llm.gemini를 가짜 HTTP로 검증한다. 실제 Gemini는 부르지 않는다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import contextlib
import errno
import json
import logging
import socket
import threading
import time
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import GeminiClient, LLMError, LLMFailure, Message, Role, Usage
from roboframework.llm.budget import BudgetedLLM, CostLedger
from roboframework.llm.client import LLMCause
from roboframework.llm.gemini import HttpRequest, HttpResponse, usage_from
from roboframework.llm.settings import LLMSettings

KEY = "AIzaSECRET-key-never-shown-123"
HELLO = [Message(role=Role.USER, content="안녕")]
USAGE = {
    "promptTokenCount": 120,
    "cachedContentTokenCount": 20,
    "toolUsePromptTokenCount": 5,
    "candidatesTokenCount": 30,
    "thoughtsTokenCount": 40,
    "totalTokenCount": 195,
}


class FakeHttp:
    """정해 둔 응답을 차례로 돌려주고 받은 요청을 남기는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.requests: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        item = self.responses.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item  # type: ignore[return-value]


def ok(body: object, status: int = 200) -> HttpResponse:
    """JSON 본문의 가짜 응답.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return HttpResponse(status=status, body=json.dumps(body).encode())


def answer(text: str = "답", reason: str = "STOP", **extra: object) -> dict[str, object]:
    """글 하나와 사용량이 있는 generateContent 응답 본문.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    body: dict[str, object] = {
        "candidates": [{"content": {"role": "model", "parts": [{"text": text}]}, "finishReason": reason}],
        "usageMetadata": USAGE,
        "modelVersion": "gemini-3.5-flash-lite-001",
    }
    body.update(extra)
    return body


def client(http: FakeHttp) -> GeminiClient:
    """가짜 HTTP를 쓰는 GeminiClient.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return GeminiClient(api_key=KEY, model="gemini-3.5-flash-lite", http=http)


def test_request_shape_and_key_in_header_only() -> None:
    """주소, 머리, 본문: 키는 머리에만 있고 시스템 메시지와 역할을 나눈다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    http = FakeHttp(ok(answer()))
    messages = [
        Message(role=Role.SYSTEM, content="규칙 하나"),
        Message(role=Role.SYSTEM, content="규칙 둘"),
        Message(role=Role.USER, content="질문"),
        Message(role=Role.ASSISTANT, content="앞 답"),
        Message(role=Role.USER, content="다음"),
    ]
    result = client(http).complete(messages, max_output_tokens=256)
    request = http.requests[0]
    assert request.method == "POST"
    assert request.url == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent"
    )
    assert KEY not in request.url
    assert request.headers["x-goog-api-key"] == KEY
    body = json.loads(request.body or b"")
    assert body == {
        "contents": [
            {"role": "user", "parts": [{"text": "질문"}]},
            {"role": "model", "parts": [{"text": "앞 답"}]},
            {"role": "user", "parts": [{"text": "다음"}]},
        ],
        "generationConfig": {"maxOutputTokens": 256},
        "systemInstruction": {"parts": [{"text": "규칙 하나\n규칙 둘"}]},
    }
    assert result.text == "답"
    assert result.model == "gemini-3.5-flash-lite-001"
    assert result.usage == Usage(
        input_tokens=125, output_tokens=70, cached_input_tokens=20, thought_tokens=40
    )
    assert KEY not in repr(request) and KEY not in repr(client(http))


def test_usage_fields() -> None:
    """빠진 칸은 0, 남는 합은 출력으로, 캐시는 입력으로 자르고, 틀린 칸은 오류다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    assert usage_from(None) is None
    assert usage_from({"promptTokenCount": 3, "candidatesTokenCount": 2, "totalTokenCount": 9}) == Usage(
        input_tokens=3, output_tokens=6
    )
    assert usage_from({"promptTokenCount": 3, "cachedContentTokenCount": 9}).cached_input_tokens == 3  # type: ignore[union-attr]
    for bad in ({"promptTokenCount": "3"}, {"promptTokenCount": -1}, {"promptTokenCount": True}, []):
        with pytest.raises(ValueError):
            usage_from(bad)


def test_thought_parts_are_dropped() -> None:
    """생각 부분(thought: true)은 글에서 뺀다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    body = answer()
    body["candidates"][0]["content"]["parts"] = [  # type: ignore[index]
        {"text": "생각", "thought": True},
        {"text": "첫"},
        {"text": "째"},
    ]
    assert client(FakeHttp(ok(body))).complete(HELLO, max_output_tokens=8).text == "첫째"


@pytest.mark.parametrize(
    ("body", "kind"),
    [
        (answer(reason="MAX_TOKENS"), LLMFailure.TRUNCATED),
        (answer(reason="CONTINUATION"), LLMFailure.TRUNCATED),
        (answer(reason="SAFETY"), LLMFailure.BLOCKED),
        (answer(reason="RECITATION"), LLMFailure.BLOCKED),
        (answer(reason="SOMETHING_NEW"), LLMFailure.BLOCKED),
        (answer(text="  "), LLMFailure.EMPTY),
        ({"candidates": [], "usageMetadata": USAGE}, LLMFailure.EMPTY),
        ({"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": USAGE}, LLMFailure.BLOCKED),
    ],
)
def test_blocked_truncated_empty_are_errors_with_usage(body: dict[str, object], kind: LLMFailure) -> None:
    """막히거나 잘리거나 빈 응답은 성공이 아니고, 쓴 토큰을 usage에 담는다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(ok(body))).complete(HELLO, max_output_tokens=8)
    assert caught.value.kind is kind
    assert caught.value.usage is not None and caught.value.usage.input_tokens == 125
    assert not caught.value.retryable and not caught.value.lost


@pytest.mark.parametrize(
    ("status", "kind", "retryable", "lost"),
    [
        (429, LLMFailure.RATE_LIMIT, True, False),
        (500, LLMFailure.SERVER, True, True),
        (503, LLMFailure.SERVER, True, True),
        (401, LLMFailure.AUTH, False, False),
        (403, LLMFailure.AUTH, False, False),
        (400, LLMFailure.BAD_REQUEST, False, False),
        (404, LLMFailure.BAD_REQUEST, False, False),
    ],
)
def test_error_status(status: int, kind: LLMFailure, retryable: bool, lost: bool) -> None:
    """오류 상태의 종류와 다시 부를 수 있음. 글에는 코드만 넣고 공급자의 글은 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    body = {"error": {"code": status, "message": f"echo {KEY} prompt", "status": "RESOURCE_EXHAUSTED"}}
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(ok(body, status))).complete(HELLO, max_output_tokens=8)
    error = caught.value
    assert (error.kind, error.retryable, error.lost) == (kind, retryable, lost)
    # 503은 원인 낱말(붐빔)을 덧붙인다(Connectors.md 4.2). 종류, 다시 부를 수 있음, lost는 그대로다.
    busy = " 붐빔(busy)" if status == 503 else ""
    assert str(error) == f"Gemini HTTP {status} RESOURCE_EXHAUSTED{busy}"
    new_shape = {"error": {"code": "rate_limit_exceeded", "message": "x"}}
    with pytest.raises(LLMError, match="rate_limit_exceeded"):
        client(FakeHttp(ok(new_shape, status))).complete(HELLO, max_output_tokens=8)


@pytest.mark.parametrize("failure", [socket.timeout("timed out"), ConnectionResetError(f"reset {KEY}"), RuntimeError(KEY)])
def test_lost_answer(failure: BaseException, caplog: pytest.LogCaptureFixture) -> None:
    """연결 실패와 시간 초과는 다시 부르지 않고 답을 잃은 것으로 본다. 키가 글과 원인에 없다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    caplog.set_level(logging.DEBUG)
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(failure)).complete(HELLO, max_output_tokens=8)
    error = caught.value
    assert (error.kind, error.retryable, error.lost) == (LLMFailure.NETWORK, False, True)
    assert KEY not in str(error) and error.__cause__ is None and error.__context__ is None
    assert KEY not in caplog.text


@pytest.mark.parametrize(
    "response",
    [
        HttpResponse(status=200, body=b"not json"),
        HttpResponse(status=200, body=b"[1]"),
        ok({"candidates": [], "usageMetadata": {"promptTokenCount": "x"}}),
        ok({"candidates": [{"content": {"parts": [{"text": "a"}]}, "finishReason": "STOP"}]}),
    ],
)
def test_malformed_200_is_lost(response: HttpResponse) -> None:
    """모양이 틀린 200이나 사용량이 없는 성공은 사용량을 모르는 실패다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(response)).complete(HELLO, max_output_tokens=8)
    assert caught.value.kind is LLMFailure.MALFORMED and caught.value.lost


def test_construction_and_from_env() -> None:
    """만들기의 검사와 from_env: 키 값과 원인 예외의 글은 오류에 없다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    built = GeminiClient.from_env("gemini-3.6-flash", lookup=lambda name: f" {KEY} " if name == "GEMINI_API_KEY" else None)
    assert built.model == "gemini-3.6-flash" and KEY not in repr(built)
    with pytest.raises(LLMError, match="is not set") as unset:
        GeminiClient.from_env("gemini-3.6-flash", lookup=lambda name: None)
    assert unset.value.kind is LLMFailure.AUTH

    def broken(name: str) -> str:
        raise OSError(KEY)

    with pytest.raises(LLMError) as caught:
        GeminiClient.from_env("gemini-3.6-flash", lookup=broken)
    assert KEY not in str(caught.value) and caught.value.__context__ is None
    for bad in ({"api_key": ""}, {"api_key": " k"}, {"model": "../x"}, {"base_url": "http://x/"}, {"timeout_seconds": 0}):
        with pytest.raises((TypeError, ValueError)) as error:
            GeminiClient(**({"api_key": KEY, "model": "m"} | bad))  # type: ignore[arg-type]
        assert KEY not in str(error.value)
    with pytest.raises(ValueError):
        client(FakeHttp()).complete([Message(role=Role.SYSTEM, content="s")], max_output_tokens=8)


def test_redirect_to_other_host_is_not_followed() -> None:
    """다른 호스트로의 301·302·303·307·308을 따라가지 않고, 그 호스트에 키를 보내지 않는다.

    로컬 서버 둘만 쓴다(127.0.0.1).

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    import http.server
    import threading

    from roboframework.llm.gemini import urllib_http

    seen: list[str | None] = []

    class Target(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(self.headers.get("x-goog-api-key"))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        do_POST = do_GET

        def log_message(self, *args: object) -> None:
            return

    target = http.server.HTTPServer(("127.0.0.1", 0), Target)
    target_url = f"http://localhost:{target.server_port}/stolen"
    status_box = [302]

    class Redirector(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("content-length", 0)))
            self.send_response(status_box[0])
            self.send_header("Location", target_url)
            self.send_header("content-length", "0")
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *args: object) -> None:
            return

    redirector = http.server.HTTPServer(("127.0.0.1", 0), Redirector)
    for server in (target, redirector):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        for status in (301, 302, 303, 307, 308):
            status_box[0] = status
            for method, body in (("POST", b"{}"), ("GET", None)):
                response = urllib_http(
                    HttpRequest(
                        method=method,
                        url=f"http://127.0.0.1:{redirector.server_port}/v1beta/models/m:generateContent",
                        headers={"x-goog-api-key": KEY, "Content-Type": "application/json"},
                        body=body,
                        timeout_seconds=5,
                    )
                )
                assert response.status == status
        assert seen == []
    finally:
        for server in (target, redirector):
            server.shutdown()
            server.server_close()
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(HttpResponse(status=302, body=b""))).complete(HELLO, max_output_tokens=8)
    assert caught.value.kind is LLMFailure.BAD_REQUEST and not caught.value.lost


@pytest.mark.parametrize(
    "body",
    [
        {"candidates": [{"content": {"parts": [{"text": "a"}]}, "finishReason": "MAX_TOKENS"}]},
        {"candidates": [{"content": {"parts": [{"text": "a"}]}, "finishReason": "SAFETY"}]},
        {"candidates": [{"content": {"parts": [{"text": " "}]}, "finishReason": "STOP"}]},
        {"candidates": []},
        {"promptFeedback": {"blockReason": "SAFETY"}},
        {"candidates": ["x"]},
    ],
)
def test_usage_less_200_failures_are_lost(body: dict[str, object]) -> None:
    """사용량이 없는 200의 실패는 값이 들었을 수 있으므로 답을 잃은 것(lost)으로 본다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(ok(body))).complete(HELLO, max_output_tokens=8)
    assert caught.value.usage is None and caught.value.lost


def _with_text(reason: str, metadata: object) -> dict[str, object]:
    body: dict[str, object] = {
        "candidates": [{"content": {"parts": [{"text": "글"}]}, "finishReason": reason}]
    }
    if metadata is not None:
        body["usageMetadata"] = metadata
    return body


@pytest.mark.parametrize("reason", ["STOP", "MAX_TOKENS", "SAFETY"])
@pytest.mark.parametrize(
    "metadata",
    [
        None,
        {},
        {"promptTokenCount": 0, "candidatesTokenCount": 0, "totalTokenCount": 0},
        {"promptTokenCount": 10},
        {"candidatesTokenCount": 10},
        {"promptTokenCount": 10, "candidatesTokenCount": 0},
        {"promptTokenCount": 0, "candidatesTokenCount": 10},
    ],
)
def test_text_with_unusable_counts_is_malformed_and_lost(reason: str, metadata: object) -> None:
    """글이 있는데 입력이나 출력 토큰이 0이거나 칸이 없으면, 끝난 까닭과 상관없이 malformed이고 lost다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(ok(_with_text(reason, metadata)))).complete(HELLO, max_output_tokens=8)
    error = caught.value
    assert (error.kind, error.usage, error.lost) == (LLMFailure.MALFORMED, None, True)


def test_thought_only_and_prompt_block_keep_their_usage() -> None:
    """글이 없고 생각만 한 답과 입력이 막힌 답은 받은 사용량으로 센다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    thought_only = {
        "candidates": [{"content": {"parts": [{"text": "생각", "thought": True}]}, "finishReason": "MAX_TOKENS"}],
        "usageMetadata": {"promptTokenCount": 10, "thoughtsTokenCount": 8},
    }
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(ok(thought_only))).complete(HELLO, max_output_tokens=8)
    assert caught.value.kind is LLMFailure.TRUNCATED and not caught.value.lost
    assert caught.value.usage == Usage(input_tokens=10, output_tokens=8, thought_tokens=8)
    blocked = {"promptFeedback": {"blockReason": "SAFETY"}, "usageMetadata": {"promptTokenCount": 10}}
    with pytest.raises(LLMError) as caught:
        client(FakeHttp(ok(blocked))).complete(HELLO, max_output_tokens=8)
    assert caught.value.kind is LLMFailure.BLOCKED and caught.value.usage == Usage(input_tokens=10, output_tokens=0)


def test_gemini_client_is_not_imported_outside_llm() -> None:
    """src에서 llm 밖의 모듈은 GeminiClient나 llm.gemini를 가져오지 않는다(create_llm으로만 얻는다).

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    import ast
    from pathlib import Path

    root = Path(__file__).resolve().parents[4] / "src" / "roboframework"
    llm_dir = root / "llm"
    offenders = []
    for path in sorted(root.rglob("*.py")):
        if llm_dir in path.parents:
            continue
        text = path.read_text(encoding="utf-8")
        if "GeminiClient" in text or "llm.gemini" in text:
            offenders.append(str(path))
            continue
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("roboframework.llm"):
                if node.module.startswith("roboframework.llm.gemini") or any(
                    alias.name in ("gemini", "GeminiClient", "*") for alias in node.names
                ):
                    offenders.append(str(path))
            if isinstance(node, ast.Import) and any(
                alias.name.startswith("roboframework.llm.gemini") for alias in node.names
            ):
                offenders.append(str(path))
    assert offenders == []


class DripServer:
    """정한 조각들을 간격을 두고 보내는 로컬 서버(127.0.0.1). 받은 요청과 끊긴 것을 적는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.pieces: list[bytes] = []
        self.wait = 0.0
        self.gap = 0.0
        self.received: list[bytes] = []
        self.cut_off = threading.Event()
        self._closing = threading.Event()
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self._listener.getsockname()[1]}/v1beta/"
        self._thread = threading.Thread(target=self._serve, daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        while True:
            try:
                peer, _ = self._listener.accept()
            except OSError:
                return
            with peer:
                if self._closing.is_set():
                    return
                try:
                    data = peer.recv(65536)
                    if not data:
                        continue
                    self.received.append(data)
                    self._closing.wait(self.wait)
                    for piece in self.pieces:
                        peer.sendall(piece)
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


def _local(server: DripServer, timeout_seconds: float) -> GeminiClient:
    made = GeminiClient(api_key=KEY, model="gemini-3.6-flash", timeout_seconds=timeout_seconds)
    # 만들기는 https만 받으므로 시험에서만 로컬 주소로 바꾼다.
    made._base_url = server.url
    return made


def _no_workers() -> bool:
    end = time.monotonic() + 5
    while time.monotonic() < end:
        if not [thread for thread in threading.enumerate() if thread.name == "urllib-http"]:
            return True
        time.sleep(0.01)
    return False


@pytest.mark.parametrize(
    "pieces",
    [
        [b"HTTP/1.1 200 OK\r\nX-Slow: ", *[b"a"] * 1000],
        [b"HTTP/1.1 200 OK\r\nContent-Length: 1000\r\n\r\n", *[b"a"] * 1000],
    ],
    ids=["slow header", "slow body"],
)
@pytest.mark.parametrize("wall", [None, 0.3])
def test_total_limit_ends_a_dripping_answer_and_counts_it_as_lost(
    server: DripServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    pieces: list[bytes],
    wall: float | None,
) -> None:
    """조금씩 끝없이 와도 전체 한도에서 시간 초과로 끝난다. 다시 부르지 않고 잡아 둔 비용이 남으며, 스레드도 끝난다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    caplog.set_level(logging.DEBUG)
    monkeypatch.setattr("roboframework.llm.gemini.BODY_SECONDS", 0.1)
    server.pieces, server.gap = pieces, 0.02
    ledger = CostLedger(tmp_path / "cost-ledger.jsonl")
    llm = BudgetedLLM(_local(server, 0.2), settings=LLMSettings(), ledger=ledger, caller="test.drip")
    started = time.monotonic()
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=8, timeout_seconds=wall)
    assert time.monotonic() - started < 3
    error = caught.value
    assert (error.kind, error.cause, error.retryable, error.lost) == (
        LLMFailure.NETWORK,
        LLMCause.TIMEOUT,
        False,
        True,
    )
    assert _no_workers() and server.cut_off.wait(5)
    assert len(server.received) == 1
    lines = [json.loads(line) for line in (tmp_path / "cost-ledger.jsonl").read_text().splitlines()]
    reserve, settle = lines
    assert Decimal(settle["cost_krw"]) == Decimal(reserve["cost_krw"]) > 0
    assert KEY not in str(error) + caplog.text


def test_long_thinking_before_the_first_byte_is_not_cut(server: DripServer, monkeypatch: pytest.MonkeyPatch) -> None:
    """첫 바이트까지 timeout_seconds 안에서 오래 기다린 뒤 본문이 나뉘어 와도 끝까지 받는다. 기본 전체 한도는 180초다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    from roboframework.llm import gemini

    assert HttpRequest(method="POST", url="https://x/").timeout_seconds + gemini.BODY_SECONDS == 180
    monkeypatch.setattr(gemini, "BODY_SECONDS", 2.0)
    body = json.dumps(
        {
            "candidates": [{"content": {"parts": [{"text": "답"}]}, "finishReason": "STOP"}],
            "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 1, "totalTokenCount": 4},
        }
    ).encode()
    head = f"HTTP/1.1 200 OK\r\nContent-Length: {len(body)}\r\n\r\n".encode()
    server.wait, server.gap = 0.7, 0.2
    server.pieces = [head, body[:20], body[20:]]
    assert _local(server, 1.0).complete(HELLO, max_output_tokens=8).text == "답"


def test_connection_after_the_limit_sends_nothing(server: DripServer, monkeypatch: pytest.MonkeyPatch) -> None:
    """버린 뒤에 이어진 연결로는 요청을 보내지 않는다(모르게 값이 들지 않게).

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    real = socket.create_connection

    def late(*args: object, **kwargs: object) -> socket.socket:
        time.sleep(0.3)
        return real(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(socket, "create_connection", late)
    with pytest.raises(LLMError) as caught:
        _local(server, 5).complete(HELLO, max_output_tokens=8, timeout_seconds=0.1)
    assert caught.value.cause is LLMCause.TIMEOUT and caught.value.lost
    assert _no_workers() and server.received == []
