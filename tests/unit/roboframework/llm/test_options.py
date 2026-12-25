"""부를 때의 인자(시간 한도, JSON 답의 스키마, 생각의 깊이)와 caller마다 하루 수의 한도를 가짜 HTTP로 검증한다.

실제 Gemini는 부르지 않는다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import datetime as dt
import json
import math
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import (
    FREE_TIER_CALLERS,
    BudgetedLLM,
    Completion,
    CostLedger,
    LLMBudgetError,
    LLMClient,
    LLMError,
    LLMFailure,
    LLMSettings,
    Message,
    ModelPrice,
    Role,
    Usage,
)
from roboframework.llm.budget import KST
from roboframework.llm.check import CONNECTION_TEST_CALLER
from roboframework.llm.client import CallOptions, ThinkingLevel
from roboframework.llm.gemini import GeminiClient, HttpRequest, HttpResponse
from roboframework.llm.settings import DEFAULT_SETTINGS

MODEL = "test-model"
SETTINGS = LLMSettings(
    model=MODEL,
    krw_per_usd=Decimal(1000),
    max_retries=2,
    retry_base_seconds=Decimal(1),
    prices=(
        ModelPrice(model=MODEL, since=dt.date(2026, 1, 1), input=Decimal(1), cached_input=Decimal(0), output=Decimal(2)),
    ),
    caller_daily_limits={"feedback": 2},
)
HELLO = [Message(role=Role.SYSTEM, content="규칙"), Message(role=Role.USER, content="hello")]
NOON = dt.datetime(2026, 12, 25, 12, 0, tzinfo=KST)
SCHEMA = {
    "type": "object",
    "properties": {
        "changes": {"type": "array", "items": {"type": "object"}},
        "refused": {"type": "array", "items": {"type": "string"}},
        "not_understood": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["changes", "refused", "not_understood"],
}


def _answer(text: str = "답") -> HttpResponse:
    body = {
        "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
    }
    return HttpResponse(status=200, body=json.dumps(body).encode())


class Recorder:
    """보낸 요청과 그것을 부른 스레드를 남기는 가짜 HTTP. delay초 동안 막을 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, text: str = "답", delay: float = 0.0) -> None:
        self.text = text
        self.delay = delay
        self.requests: list[HttpRequest] = []
        self.threads: list[int] = []
        self.release = threading.Event()

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        self.threads.append(threading.get_ident())
        if self.delay:
            self.release.wait(self.delay)
        return _answer(self.text)

    def body(self, index: int = -1) -> dict[str, object]:
        raw = self.requests[index].body
        assert raw is not None
        return json.loads(raw)


class Scripted(LLMClient):
    """정해 둔 결과나 예외를 차례로 내고 받은 인자를 남기는 가짜 안 클라이언트.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    model = MODEL

    def __init__(self, *results: object) -> None:
        self.results = list(results)
        self.options: list[CallOptions] = []

    def _complete(self, messages: tuple[Message, ...], max_output_tokens: int, options: CallOptions) -> Completion:
        self.options.append(options)
        item = self.results.pop(0) if self.results else None
        if isinstance(item, BaseException):
            raise item
        return Completion(text="ok", usage=Usage(input_tokens=1, output_tokens=1), model=MODEL)


class Ticker:
    """sleep이 흘려보내는 가짜 단조 시계.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.now = 0.0
        self.slept: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


def _wrapped(inner: LLMClient, path: Path, caller: str = "agent.test", **extra: object) -> BudgetedLLM:
    return BudgetedLLM(
        inner,
        settings=SETTINGS,
        ledger=CostLedger(path),
        caller=caller,
        clock=lambda: NOON,
        jitter=lambda: 0.0,
        **extra,  # type: ignore[arg-type]
    )


def _rate_limited() -> LLMError:
    return LLMError("Gemini HTTP 429", kind=LLMFailure.RATE_LIMIT, retryable=True)


def test_without_options_the_request_is_unchanged() -> None:
    """인자를 주지 않으면 본문, 시간, 부르는 스레드가 넣기 전과 같다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    http = Recorder()
    client = GeminiClient(api_key="k", model=MODEL, http=http)
    result = client.complete(HELLO, max_output_tokens=50)
    assert result.text == "답"
    assert http.body() == {
        "contents": [{"role": "user", "parts": [{"text": "hello"}]}],
        "generationConfig": {"maxOutputTokens": 50},
        "systemInstruction": {"parts": [{"text": "규칙"}]},
    }
    assert http.requests[0].timeout_seconds == 120
    assert http.threads == [threading.get_ident()]
    assert client.request_body(tuple(HELLO), 50) == client.request_body(tuple(HELLO), 50, CallOptions())


def test_response_schema_uses_json_mode_and_returns_the_text_as_is() -> None:
    """스키마를 주면 JSON 출력 칸으로 보내고, 답의 글은 검사하지 않고 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    http = Recorder(text="JSON이 아닌 글")
    client = GeminiClient(api_key="k", model=MODEL, http=http)
    result = client.complete(HELLO, max_output_tokens=512, response_schema=SCHEMA)
    assert result.text == "JSON이 아닌 글"
    config = http.body()["generationConfig"]
    assert config == {"maxOutputTokens": 512, "responseMimeType": "application/json", "responseJsonSchema": SCHEMA}


def test_thinking_level_field_and_model_table() -> None:
    """생각의 깊이는 대문자 값으로 보내고, 모델 표가 받지 않는 값은 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    http = Recorder()
    lite = GeminiClient(api_key="k", model="gemini-3.5-flash-lite", http=http)
    lite.complete(HELLO, max_output_tokens=10, thinking_level="minimal")
    assert http.body()["generationConfig"] == {"maxOutputTokens": 10, "thinkingConfig": {"thinkingLevel": "MINIMAL"}}
    flash = GeminiClient(api_key="k", model="gemini-3.8-flash", http=http)
    with pytest.raises(LLMError) as caught:
        flash.complete(HELLO, max_output_tokens=10, thinking_level=ThinkingLevel.MINIMAL)
    assert caught.value.kind is LLMFailure.BAD_REQUEST and len(http.requests) == 1
    flash.complete(HELLO, max_output_tokens=10, thinking_level="low")
    assert http.body()["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "LOW"}  # type: ignore[index]


def test_attempt_timeout_is_a_wall_clock_limit() -> None:
    """한 시도의 한도를 넘는 느린 답은 기다리지 않고 network(lost)로 끝낸다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    http = Recorder(delay=5.0)
    client = GeminiClient(api_key="k", model=MODEL, http=http)
    started = time.monotonic()
    with pytest.raises(LLMError) as caught:
        client.complete(HELLO, max_output_tokens=10, timeout_seconds=0.2)
    http.release.set()
    assert time.monotonic() - started < 2
    assert caught.value.kind is LLMFailure.NETWORK and caught.value.lost
    assert "timed out after 0.2 s" in str(caught.value)
    assert http.requests[0].timeout_seconds == 0.2
    assert http.threads[0] != threading.get_ident()


def test_total_timeout_on_a_slow_answer_keeps_the_reserved_cost(tmp_path: Path) -> None:
    """전체 한도를 넘은 시도는 network이고 비용은 잡아 둔 만큼 남는다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    http = Recorder(delay=5.0)
    path = tmp_path / "cost.jsonl"
    llm = _wrapped(GeminiClient(api_key="k", model=MODEL, http=http), path)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=100, total_timeout_seconds=0.3)
    http.release.set()
    assert caught.value.kind is LLMFailure.NETWORK
    reserve, settle = [json.loads(line) for line in path.read_text().splitlines()]
    assert settle["cost_krw"] == reserve["cost_krw"] and Decimal(reserve["cost_krw"]) > 0
    assert http.requests[0].timeout_seconds <= 0.3


def test_total_timeout_stops_retrying_when_time_runs_short(tmp_path: Path) -> None:
    """다시 부르기 전에 남은 전체 시간이 기다림보다 짧으면 다시 부르지 않고 network로 끝낸다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    ticker = Ticker()
    inner = Scripted(_rate_limited(), _rate_limited(), None)
    llm = _wrapped(inner, tmp_path / "cost.jsonl", sleep=ticker.sleep, monotonic=ticker.monotonic)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=10, timeout_seconds=60, total_timeout_seconds=1.5)
    assert caught.value.kind is LLMFailure.NETWORK and not caught.value.lost
    assert "total time limit" in str(caught.value)
    assert ticker.slept == [1.0]
    assert [option.timeout_seconds for option in inner.options] == [1.5, 0.5]
    assert all(option.total_timeout_seconds is None for option in inner.options)
    # 전체 한도가 없으면 지금처럼 다 다시 부른다.
    again = Scripted(_rate_limited(), _rate_limited(), None)
    plain = _wrapped(again, tmp_path / "other.jsonl", sleep=ticker.sleep, monotonic=ticker.monotonic)
    assert plain.complete(HELLO, max_output_tokens=10).text == "ok"
    assert [option.timeout_seconds for option in again.options] == [None, None, None]


def test_per_caller_daily_limit_counts_retries_and_resets_by_kst_day(tmp_path: Path) -> None:
    """설정에 있는 caller는 오늘(KST) 부른 수가 한도면 공급자를 부르지 않는다. 다시 부르기도 센다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    path = tmp_path / "cost.jsonl"
    now = [NOON]
    ticker = Ticker()
    inner = Scripted(_rate_limited(), None)
    llm = BudgetedLLM(
        inner, settings=SETTINGS, ledger=CostLedger(path), caller="feedback",
        clock=lambda: now[0], jitter=lambda: 0.0, sleep=ticker.sleep,
    )
    llm.complete(HELLO, max_output_tokens=10)
    assert len(inner.options) == 2
    with pytest.raises(LLMBudgetError) as caught:
        llm.complete(HELLO, max_output_tokens=10)
    assert caught.value.kind is LLMFailure.BUDGET and "feedback" in str(caught.value)
    assert len(inner.options) == 2
    other = _wrapped(Scripted(), path, caller="agent.other")
    for _ in range(5):
        other.complete(HELLO, max_output_tokens=10)
    now[0] = dt.datetime(2026, 12, 26, 0, 1, tzinfo=KST)
    llm.complete(HELLO, max_output_tokens=10)
    assert len(inner.options) == 3


def test_free_pass_holds_when_http_runs_in_another_thread() -> None:
    """시간 한도로 http가 다른 스레드에서 돌아도 무료의 허락은 겉싸개 안에서만 열린다.

    @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
    """
    http = Recorder()
    model = DEFAULT_SETTINGS.free_model
    client = GeminiClient(api_key="free-k", model=model, tier="free", http=http)
    with pytest.raises(LLMError) as caught:
        client.complete(HELLO, max_output_tokens=10, timeout_seconds=5)
    assert caught.value.kind is LLMFailure.NOT_ALLOWED and http.requests == []
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        llm = BudgetedLLM(
            client, settings=DEFAULT_SETTINGS, ledger=CostLedger(Path(folder) / "c.jsonl"),
            caller=CONNECTION_TEST_CALLER, clock=lambda: NOON, tier="free",
        )
        assert llm.complete(HELLO, max_output_tokens=10, timeout_seconds=5).text == "답"
    assert http.threads[0] != threading.get_ident()
    with pytest.raises(LLMError):
        client.complete(HELLO, max_output_tokens=10, timeout_seconds=5)
    assert len(http.requests) == 1


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        ({"timeout_seconds": 0}, ValueError),
        ({"timeout_seconds": -1}, ValueError),
        ({"total_timeout_seconds": math.nan}, ValueError),
        ({"total_timeout_seconds": math.inf}, ValueError),
        ({"timeout_seconds": True}, TypeError),
        ({"timeout_seconds": "60"}, TypeError),
        ({"response_schema": ["not", "a", "mapping"]}, TypeError),
        ({"response_schema": {"type": {1, 2}}}, TypeError),
        ({"thinking_level": "off"}, ValueError),
        ({"thinking_level": "MINIMAL"}, ValueError),
    ],
)
def test_options_are_checked_before_calling(arguments: dict[str, object], error: type) -> None:
    """틀린 인자는 부르기 전에 TypeError나 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    http = Recorder()
    client = GeminiClient(api_key="k", model=MODEL, http=http)
    with pytest.raises(error):
        client.complete(HELLO, max_output_tokens=10, **arguments)  # type: ignore[arg-type]
    assert http.requests == []


def test_feedback_is_paid_only_with_six_calls_a_day() -> None:
    """피드백의 caller는 무료의 허락 목록에 없고, 기본 하루 한도는 피드백 6번, 수집 200번, 제안하는 에이전트 12번과 6번이다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    assert "feedback" not in FREE_TIER_CALLERS
    assert dict(DEFAULT_SETTINGS.caller_daily_limits) == {
        "feedback": 6,
        "agent.collect.read": 200,
        "agent.model.propose": 12,
        "agent.trade.propose": 6,
    }
    with pytest.raises(ValueError):
        LLMSettings(caller_daily_limits={"feedback": 0})
    with pytest.raises(ValueError):
        LLMSettings(caller_daily_limits={"bad name": 1})


def test_caller_limits_are_read_from_toml(tmp_path: Path) -> None:
    """llm.toml의 [caller_daily_limits] 표를 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    from roboframework.llm.settings import load_settings

    path = tmp_path / "llm.toml"
    path.write_text("[caller_daily_limits]\nfeedback = 3\n\"agent.other\" = 10\n")
    assert dict(load_settings(path).caller_daily_limits) == {"feedback": 3, "agent.other": 10}
