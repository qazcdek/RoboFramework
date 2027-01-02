"""무료의 다시 부르기와 모델 넘기기, 오류의 원인 낱말을 실제 답의 모양을 본뜬 가짜 HTTP로 검증한다.

실제 Gemini는 부르지 않는다. 오류 본문은 2026-12-25에 리드가 받은 실제 답의 모양이다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import datetime as dt
import json
import threading
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.llm import (
    BudgetedLLM,
    CostLedger,
    LLMBudgetError,
    LLMError,
    LLMFailure,
    Message,
    Role,
    Usage,
)
from roboframework.llm.budget import KST, create_llm
from roboframework.llm.check import CONNECTION_TEST_CALLER, main
from roboframework.llm.client import LLMCause
from roboframework.llm.gemini import (
    FREE_KEY_NAME,
    KEY_NAME,
    GeminiClient,
    HttpRequest,
    HttpResponse,
    error_cause,
)
from roboframework.llm.settings import DEFAULT_SETTINGS, LLMSettings

FREE_KEY = "free-key-CCCC-2222222222222222222222"
PAID_KEY = "paid-key-DDDD-3333333333333333333333"
NOON = dt.datetime(2026, 12, 25, 12, 0, tzinfo=KST)
HELLO = [Message(role=Role.USER, content="hello")]
LITE, FLASH, MID, OLD = "gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-3.6-flash", "gemini-3.1-flash-lite"
BUSY_TEXT = "This model is currently experiencing high demand. Spikes in demand are usually temporary."
BUSY = json.dumps({"error": {"code": 503, "message": BUSY_TEXT, "status": "UNAVAILABLE"}}).encode()


def _quota(quota_id: str, delay: str, value: str = "20") -> bytes:
    """실제 429 RESOURCE_EXHAUSTED 본문의 모양(QuotaFailure, RetryInfo).

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return json.dumps(
        {
            "error": {
                "code": 429,
                "message": f"You exceeded your current quota. key={FREE_KEY}",
                "status": "RESOURCE_EXHAUSTED",
                "details": [
                    {"@type": "type.googleapis.com/google.rpc.Help", "links": [{"url": "https://ai.google.dev"}]},
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [
                            {
                                "quotaMetric": "generativelanguage.googleapis.com/generate_content_free_tier_requests",
                                "quotaId": quota_id,
                                "quotaDimensions": {"location": "global", "model": "gemini-3.8-flash"},
                                "quotaValue": value,
                            }
                        ],
                    },
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": delay},
                ],
            }
        }
    ).encode()


DAILY = _quota("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "78604s")
MINUTE = _quota("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "30s", "5")
SIXTY_MINUTE = _quota("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "60s", "5")
LONG_MINUTE = _quota("GenerateRequestsPerMinutePerProjectPerModel-FreeTier", "200s", "5")


def _ok(model: str) -> HttpResponse:
    body = {
        "candidates": [{"content": {"parts": [{"text": "OK"}]}, "finishReason": "STOP"}],
        "usageMetadata": {"promptTokenCount": 8, "candidatesTokenCount": 1, "thoughtsTokenCount": 40},
        "modelVersion": f"{model}-001",
    }
    return HttpResponse(status=200, body=json.dumps(body).encode())


class Gemini:
    """모델마다 정해 둔 답(상태 번호, "slow", "ok")을 차례로 주는 가짜 Gemini. 보낸 요청을 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, scripts: dict[str, list[object]] | None = None) -> None:
        scripts = scripts or {}
        self.scripts = {name: list(items) for name, items in scripts.items()}
        self.requests: list[tuple[str, HttpRequest]] = []
        self.release = threading.Event()
        self.ticker: Ticker | None = None

    def script(self, model: str, *items: object) -> None:
        self.scripts[model] = list(items)

    def models(self) -> list[str]:
        return [model for model, _ in self.requests]

    def __call__(self, request: HttpRequest) -> HttpResponse:
        model = request.url.split("/models/")[1].split(":")[0]
        self.requests.append((model, request))
        items = self.scripts.get(model, [])
        item = items.pop(0) if items else "ok"
        if item == "slow":
            self.release.wait(5)
            return _ok(model)
        if item == "ok":
            return _ok(model)
        if item == 503:
            return HttpResponse(status=503, body=BUSY)
        if item == "daily":
            return HttpResponse(status=429, body=DAILY)
        if item == "minute":
            return HttpResponse(status=429, body=MINUTE)
        if item == "long":
            return HttpResponse(status=429, body=LONG_MINUTE)
        if item == "sixty":
            return HttpResponse(status=429, body=SIXTY_MINUTE)
        if item == "late503":
            # 11초 뒤에 온 붐빔. 가짜 단조 시계를 흘린다.
            assert self.ticker is not None
            self.ticker.now += 11
            return HttpResponse(status=503, body=BUSY)
        raise AssertionError(item)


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


def _free(
    http: Gemini,
    path: Path,
    ticker: Ticker,
    *,
    models: tuple[str, ...] = (LITE, FLASH, MID, OLD),
    settings: LLMSettings = DEFAULT_SETTINGS,
    clock: list[dt.datetime] | None = None,
) -> BudgetedLLM:
    first = GeminiClient(api_key=FREE_KEY, model=models[0], tier="free", http=http)
    now = clock or [NOON]
    return BudgetedLLM(
        first,
        settings=settings,
        ledger=CostLedger(path),
        caller=CONNECTION_TEST_CALLER,
        clock=lambda: now[0],
        jitter=lambda: 0.5,
        sleep=ticker.sleep,
        monotonic=ticker.monotonic,
        tier="free",
        fallbacks=tuple(first.with_model(model) for model in models[1:]),
    )


def _rows(path: Path) -> list[dict[str, object]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_error_cause_reads_the_real_shapes() -> None:
    """503은 붐빔, 429는 quotaId로 하루와 분을 나누고 retryDelay와 quotaValue를 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    assert error_cause(503, BUSY) == (LLMCause.BUSY, None, None)
    assert error_cause(429, DAILY) == (LLMCause.DAILY_QUOTA, 78604.0, 20)
    assert error_cause(429, MINUTE) == (LLMCause.MINUTE_QUOTA, 30.0, None)
    assert error_cause(429, b'{"error": {"code": 429}}') == (None, None, None)
    assert error_cause(429, b"not json") == (None, None, None)
    assert error_cause(500, BUSY) == (None, None, None)


@pytest.mark.parametrize(
    ("item", "kind", "retryable", "words"),
    [
        (503, LLMFailure.SERVER, True, "Gemini HTTP 503 UNAVAILABLE 붐빔(busy)"),
        ("daily", LLMFailure.RATE_LIMIT, False, "Gemini HTTP 429 RESOURCE_EXHAUSTED 하루 한도(daily_quota) limit 20"),
        ("minute", LLMFailure.RATE_LIMIT, True, "Gemini HTTP 429 RESOURCE_EXHAUSTED 분 한도(minute_quota)"),
    ],
)
def test_error_text_uses_our_words_only(item: object, kind: LLMFailure, retryable: bool, words: str) -> None:
    """오류 글은 상태, 코드, 우리 낱말만 담고 공급자의 글과 키는 담지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    http = Gemini()
    http.script(LITE, item)
    client = GeminiClient(api_key=PAID_KEY, model=LITE, http=http)
    with pytest.raises(LLMError) as caught:
        client.complete(HELLO, max_output_tokens=10)
    error = caught.value
    assert str(error) == words and (error.kind, error.retryable) == (kind, retryable)
    assert "demand" not in str(error) and "quota." not in str(error) and FREE_KEY not in str(error)


def test_busy_free_model_is_retried_with_growing_jittered_waits(tmp_path: Path) -> None:
    """무료의 503은 같은 모델에서 다시 부르고, 기다림은 지수로 늘며 흔들린다. 첫 시도는 45초 한도다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, 503, 503, 503, "ok")
    ticker = Ticker()
    result = _free(http, tmp_path / "c.jsonl", ticker).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{LITE}-001"
    assert http.models() == [LITE] * 4
    # retry_base_seconds 2, 흔들림 0.5: 3, 6, 12초.
    assert ticker.slept == [3.0, 6.0, 12.0]
    assert {request.timeout_seconds for _, request in http.requests} == {45.0}


def test_timeouts_are_retried_then_the_next_free_model_answers(tmp_path: Path) -> None:
    """무료의 시간 초과는 다시 부르고, 그래도 안 되면 다음 무료 모델로 넘어가 답한 모델이 기록에 남는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, "slow", "slow")
    ticker = Ticker()
    settings = LLMSettings(free_max_retries=1)
    path = tmp_path / "c.jsonl"
    result = _free(http, path, ticker, settings=settings).complete(HELLO, max_output_tokens=512, timeout_seconds=0.1)
    http.release.set()
    assert result.model == f"{FLASH}-001"
    assert http.models() == [LITE, LITE, FLASH]
    settles = [row for row in _rows(path) if row["kind"] == "settle"]
    assert [row["model"] for row in settles] == [LITE, LITE, FLASH]
    assert all(row["cost_krw"] == "0" and row["tier"] == "free" for row in settles)


def test_daily_quota_moves_on_and_is_remembered_until_pacific_midnight(tmp_path: Path) -> None:
    """하루 한도의 429는 다시 부르지 않고 넘어가며, 그 모델은 태평양 자정까지 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(FLASH, "daily")
    ticker = Ticker()
    path = tmp_path / "c.jsonl"
    clock = [dt.datetime(2026, 12, 25, 16, 0, tzinfo=KST)]
    llm = _free(http, path, ticker, models=(FLASH, MID), clock=clock)
    assert llm.complete(HELLO, max_output_tokens=512).model == f"{MID}-001"
    assert http.models() == [FLASH, MID] and ticker.slept == []
    marked = [row for row in _rows(path) if row.get("cause") == "daily_quota"]
    assert len(marked) == 1 and marked[0]["model"] == FLASH and marked[0]["kind"] == "settle"
    # 다른 프로세스가 같은 기록을 써도 안다.
    other = _free(http, path, ticker, models=(FLASH, MID), clock=clock)
    other.complete(HELLO, max_output_tokens=512)
    assert http.models() == [FLASH, MID, MID]
    # 태평양 12-25의 자정은 KST 12-25 17:00이다.
    clock[0] = dt.datetime(2026, 12, 25, 17, 1, tzinfo=KST)
    other.complete(HELLO, max_output_tokens=512)
    assert http.models()[-1] == FLASH


def test_per_model_daily_requests_count_failures_too(tmp_path: Path) -> None:
    """모델마다 하루 수는 실패한 요청도 세고, 차면 그 모델을 부르지 않는다. 기본 숫자는 S66의 값이다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    assert dict(DEFAULT_SETTINGS.free_model_requests_per_day) == {LITE: 450, FLASH: 20}
    assert dict(DEFAULT_SETTINGS.free_model_requests_per_minute) == {LITE: 12}
    assert (DEFAULT_SETTINGS.free_default_requests_per_minute, DEFAULT_SETTINGS.free_default_requests_per_day) == (5, 20)
    http = Gemini()
    http.script(FLASH, 503, "ok")
    ticker = Ticker()
    settings = LLMSettings(free_model_requests_per_day={FLASH: 2}, free_max_retries=1)
    llm = _free(http, tmp_path / "c.jsonl", ticker, models=(FLASH, MID), settings=settings)
    assert llm.complete(HELLO, max_output_tokens=512).model == f"{FLASH}-001"
    assert llm.complete(HELLO, max_output_tokens=512).model == f"{MID}-001"
    assert http.models() == [FLASH, FLASH, MID]


def test_without_fallback_only_the_chosen_model_is_called(tmp_path: Path) -> None:
    """넘어가지 않게 하면 고른 모델만 부르고, 까닭을 우리 낱말로 알린다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, 503, 503)
    ticker = Ticker()
    llm = _free(http, tmp_path / "c.jsonl", ticker, models=(LITE,), settings=LLMSettings(free_max_retries=1))
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=512)
    assert http.models() == [LITE, LITE]
    assert str(caught.value) == f"free tier gave no answer: {LITE} 붐빔(busy) x2"
    assert caught.value.cause is LLMCause.BUSY and caught.value.kind is LLMFailure.SERVER


def test_all_free_models_failing_explains_each_and_never_uses_paid(tmp_path: Path) -> None:
    """모든 무료 모델이 안 되면 모델마다의 까닭을 적고, 유료 키는 어디에도 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, 503)
    http.script(FLASH, "daily")
    http.script(MID, "minute", "minute")
    http.script(OLD, 503)
    ticker = Ticker()
    llm = _free(http, tmp_path / "c.jsonl", ticker, settings=LLMSettings(free_max_retries=0))
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=512)
    text = str(caught.value)
    assert text == (
        f"free tier gave no answer: {LITE} 붐빔(busy); {FLASH} 하루 한도(daily_quota); "
        f"{MID} 분 한도(minute_quota); {OLD} 붐빔(busy)"
    )
    assert {request.headers["x-goog-api-key"] for _, request in http.requests} == {FREE_KEY}
    assert "demand" not in text and FREE_KEY not in text


def test_minute_quota_waits_at_least_the_retry_delay_and_total_limit_stops(tmp_path: Path) -> None:
    """분 한도는 RetryInfo만큼은 기다리고, 기다릴 시간이 모자라면 기다리지 않고 그 모델을 그만둔다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, "minute", "minute", "minute")
    ticker = Ticker()
    llm = _free(http, tmp_path / "c.jsonl", ticker, models=(LITE,))
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=512, total_timeout_seconds=70)
    assert ticker.slept == [30.0, 30.0]
    assert str(caught.value) == f"free tier gave no answer: {LITE} 분 한도(minute_quota) x3 (no time left to wait)"


def test_model_minute_limit_moves_on_and_shadow_limit_stops(tmp_path: Path) -> None:
    """그 모델의 분 한도에 걸리면 다음 모델로 넘어가고, 모든 모델에 같은 그림자 값 한도면 앞의 까닭과 함께 멈춘다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, 503, 503, 503)
    ticker = Ticker()
    settings = LLMSettings(free_model_requests_per_minute={LITE: 2})
    result = _free(http, tmp_path / "c.jsonl", ticker, settings=settings).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{FLASH}-001" and http.models() == [LITE, LITE, FLASH]
    # 그림자 값: lite 한 시도를 약 2.06원으로 잡고 503은 잡은 만큼 남으므로 3원 한도면 두 번째 시도에서 걸린다.
    http2 = Gemini()
    http2.script(LITE, 503, 503, 503)
    tight = LLMSettings(free_shadow_daily_limit_krw="3")
    with pytest.raises(LLMBudgetError) as caught:
        _free(http2, tmp_path / "d.jsonl", Ticker(), settings=tight).complete(HELLO, max_output_tokens=512)
    assert "shadow daily limit" in str(caught.value) and f"before that: {LITE} 붐빔(busy)" in str(caught.value)
    assert http2.models() == [LITE]


def test_paid_is_unchanged_no_fallback_and_timeouts_not_retried(tmp_path: Path) -> None:
    """유료는 모델을 넘기지 않고, 시간 초과를 다시 부르지 않으며, 503은 전처럼 max_retries번 다시 부른다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    paid = GeminiClient(api_key=PAID_KEY, model=LITE, http=http)
    with pytest.raises(ValueError):
        BudgetedLLM(paid, settings=DEFAULT_SETTINGS, ledger=CostLedger(tmp_path / "x.jsonl"), caller="agent.a",
                    fallbacks=(paid.with_model(FLASH),))
    ticker = Ticker()
    llm = BudgetedLLM(paid, settings=DEFAULT_SETTINGS, ledger=CostLedger(tmp_path / "c.jsonl"), caller="agent.a",
                      clock=lambda: NOON, jitter=lambda: 0.0, sleep=ticker.sleep, monotonic=ticker.monotonic)
    http.script(LITE, 503, 503, 503)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=10)
    assert caught.value.kind is LLMFailure.SERVER and http.models() == [LITE] * 3
    assert ticker.slept == [2.0, 4.0]
    assert {request.timeout_seconds for _, request in http.requests} == {120}
    http.script(LITE, "slow")
    with pytest.raises(LLMError) as slow:
        llm.complete(HELLO, max_output_tokens=10, timeout_seconds=0.1)
    http.release.set()
    assert slow.value.cause is LLMCause.TIMEOUT and "시간 초과(timeout)" in str(slow.value)
    assert http.models() == [LITE] * 4


def test_unsupported_thinking_level_is_refused_before_reserving(tmp_path: Path) -> None:
    """모델이 받지 않는 생각 값은 기록에 잡기 전에 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    http = Gemini()
    path = tmp_path / "c.jsonl"
    llm = BudgetedLLM(GeminiClient(api_key=PAID_KEY, model=FLASH, http=http), settings=DEFAULT_SETTINGS,
                      ledger=CostLedger(path), caller="agent.a", clock=lambda: NOON)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=10, thinking_level="minimal")
    assert caught.value.kind is LLMFailure.BAD_REQUEST
    assert not path.exists() and http.requests == []


def test_schema_field_order_is_kept_and_timeouts_have_an_upper_end() -> None:
    """스키마의 칸 차례는 준 대로 보내고, 시간 한도는 3,600초를 넘지 못한다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    http = Gemini()
    client = GeminiClient(api_key=PAID_KEY, model=LITE, http=http)
    schema = {"type": "object", "properties": {"reason": {"type": "string"}, "answer": {"type": "string"}}}
    client.complete(HELLO, max_output_tokens=10, response_schema=schema)
    raw = http.requests[0][1].body
    assert raw is not None
    text = raw.decode()
    assert text.index('"reason"') < text.index('"answer"')
    for bad in (3601, 10**9):
        with pytest.raises(ValueError):
            client.complete(HELLO, max_output_tokens=10, total_timeout_seconds=bad)


def test_time_is_checked_again_after_reserving(tmp_path: Path) -> None:
    """잡는 동안 전체 시간이 다 되면 0원으로 끝맺고 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    ticker = Ticker()

    class SlowLedger(CostLedger):
        def reserve(self, **kwargs: object) -> str:  # type: ignore[override]
            ticker.now += 10
            return super().reserve(**kwargs)  # type: ignore[arg-type]

    http = Gemini()
    path = tmp_path / "c.jsonl"
    llm = BudgetedLLM(GeminiClient(api_key=PAID_KEY, model=LITE, http=http), settings=DEFAULT_SETTINGS,
                      ledger=SlowLedger(path), caller="agent.a", clock=lambda: NOON, monotonic=ticker.monotonic)
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=10, total_timeout_seconds=5)
    assert caught.value.kind is LLMFailure.NETWORK and http.requests == []
    settle = _rows(path)[-1]
    assert settle["kind"] == "settle" and float(str(settle["cost_krw"])) == 0


def test_connection_test_uses_512_tokens_and_can_stay_on_one_model(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """연결 시험은 512 토큰으로 보내 답한 모델을 찍고, --no-fallback이면 고른 모델만 부른다.

    @doc: knowledge/semantic/design/Connectors.md#49-연결-시험
    """
    http = Gemini()
    http.script(LITE, "daily")
    options = {
        "environ": {"ROBOFRAMEWORK_LLM_DIR": str(tmp_path)},
        "lookup": {FREE_KEY_NAME: FREE_KEY, KEY_NAME: PAID_KEY}.get,
        "http": http,
        "clock": lambda: NOON,
    }
    assert main(["check", "--tier", "free"], **options) == 0
    out = capsys.readouterr().out
    first = json.loads(http.requests[0][1].body or b"{}")
    assert first["generationConfig"]["maxOutputTokens"] == 512
    assert f"model={FLASH}-001" in out and http.models() == [LITE, FLASH]
    http.script(MID, 503, 503, 503, 503)
    assert main(["check", "--tier", "free", "--model", MID, "--no-fallback"], **options) == 1
    err = capsys.readouterr().err
    assert "붐빔(busy)" in err and http.models()[2:] == [MID] * 4


def test_create_llm_orders_free_fallbacks_and_paid_has_none(tmp_path: Path) -> None:
    """create_llm의 무료는 고른 모델 다음 무료 모델 표의 차례로 넘어가고, 유료는 넘어갈 모델이 없다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    keys = {FREE_KEY_NAME: FREE_KEY, KEY_NAME: PAID_KEY}
    common = {"environ": {"ROBOFRAMEWORK_LLM_DIR": str(tmp_path)}, "lookup": keys.get, "http": Gemini()}
    free = create_llm(CONNECTION_TEST_CALLER, tier="free", **common)  # type: ignore[arg-type]
    assert [client.model for client in free._clients] == [LITE, FLASH, MID, OLD]
    single = create_llm(CONNECTION_TEST_CALLER, tier="free", fallback=False, **common)  # type: ignore[arg-type]
    assert [client.model for client in single._clients] == [LITE]
    paid = create_llm("agent.a", **common)  # type: ignore[arg-type]
    assert [client.model for client in paid._clients] == [DEFAULT_SETTINGS.model]


def _level(http: Gemini, index: int) -> object:
    body = json.loads(http.requests[index][1].body or b"{}")
    return body["generationConfig"].get("thinkingConfig", {}).get("thinkingLevel")


def test_default_thinking_level_is_low_and_the_caller_wins(tmp_path: Path) -> None:
    """설정의 기본 생각 수준(low)을 받는 모델에만 넣고, 부르는 쪽이 준 값이 이기며, 빈 글이면 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#44-설정
    """
    assert DEFAULT_SETTINGS.thinking_level == "low"
    http = Gemini()

    def budgeted(model: str, settings: LLMSettings = DEFAULT_SETTINGS) -> BudgetedLLM:
        return BudgetedLLM(GeminiClient(api_key=PAID_KEY, model=model, http=http), settings=settings,
                           ledger=CostLedger(tmp_path / "c.jsonl"), caller="agent.a", clock=lambda: NOON)

    budgeted(FLASH).complete(HELLO, max_output_tokens=10)
    budgeted(FLASH).complete(HELLO, max_output_tokens=10, thinking_level="high")
    budgeted(FLASH, LLMSettings(thinking_level="minimal")).complete(HELLO, max_output_tokens=10)
    budgeted(LITE, LLMSettings(thinking_level="")).complete(HELLO, max_output_tokens=10)
    assert [_level(http, i) for i in range(4)] == ["LOW", "HIGH", None, None]
    with pytest.raises(ValueError):
        LLMSettings(thinking_level="max")
    # 표에 없는 모델에는 보내지 않는다. 겉싸개 없이 부르면 전처럼 넣지 않는다.
    unknown = GeminiClient(api_key=PAID_KEY, model="gemini-9-pro", http=http)
    assert not unknown.accepts_thinking_level("low")  # type: ignore[arg-type]
    GeminiClient(api_key=PAID_KEY, model=FLASH, http=http).complete(HELLO, max_output_tokens=10)
    assert _level(http, 4) is None


def test_flash_retries_at_most_twice_then_moves_on(tmp_path: Path) -> None:
    """3.8은 503과 시간 초과도 하루 수에 드므로 많아야 2번(합쳐 3번) 다시 부르고 다음 무료 모델로 넘어간다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    assert dict(DEFAULT_SETTINGS.free_model_max_retries) == {FLASH: 2}
    assert DEFAULT_SETTINGS.free_max_retries == 3
    http = Gemini()
    http.script(FLASH, 503, 503, 503, 503)
    ticker = Ticker()
    result = _free(http, tmp_path / "c.jsonl", ticker, models=(FLASH, MID)).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{MID}-001"
    assert http.models() == [FLASH, FLASH, FLASH, MID]
    # 설정값만 바꾸면 다른 수가 된다.
    http2 = Gemini()
    http2.script(MID, 503, 503)
    settings = LLMSettings(free_model_max_retries={MID: 1})
    _free(http2, tmp_path / "d.jsonl", Ticker(), models=(MID, OLD), settings=settings).complete(HELLO, max_output_tokens=512)
    assert http2.models() == [MID, MID, OLD]


def test_silent_default_model_leaves_time_for_the_next(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """고른 모델만 답이 없으면 시간 초과를 1번만 다시 부르고, 전체 180초 안에 다음 모델이 답한다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    ticker = Ticker()
    original = GeminiClient._send_within
    limits: list[float] = []

    def silent_lite(self: GeminiClient, request: HttpRequest, seconds: float) -> tuple[object, str | None]:
        # 고른 모델은 한도만큼 시간을 쓰고 답하지 않는다(가짜 단조 시계를 흘린다).
        limits.append(seconds)
        if self.model == LITE:
            ticker.now += seconds
            return None, f"timed out after {seconds:g} s"
        return original(self, request, seconds)

    monkeypatch.setattr(GeminiClient, "_send_within", silent_lite)
    result = _free(http, tmp_path / "c.jsonl", ticker).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{FLASH}-001" and http.models() == [FLASH]
    # lite 45초 두 번과 기다림 3초 뒤 남은 87초의 절반이 flash의 한도다.
    assert limits == [45.0, 45.0, 43.5] and ticker.now < 180


def test_long_retry_delay_moves_on_without_waiting(tmp_path: Path) -> None:
    """retryDelay가 남은 시간보다 길면(200초) 기다리지 않고 다음 모델로 간다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, "long")
    ticker = Ticker()
    result = _free(http, tmp_path / "c.jsonl", ticker, models=(LITE, FLASH)).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{FLASH}-001" and ticker.slept == [] and http.models() == [LITE, FLASH]


def test_fallback_without_thinking_level_or_price_is_skipped(tmp_path: Path) -> None:
    """넘어갈 모델이 생각 값을 받지 않거나 값이 없으면 건너뛰고, 고른 모델이 받지 않으면 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(MID, 503)
    settings = LLMSettings(free_max_retries=0)
    llm = _free(http, tmp_path / "c.jsonl", Ticker(), models=(MID, FLASH, OLD), settings=settings)
    result = llm.complete(HELLO, max_output_tokens=512, thinking_level="minimal")
    assert result.model == f"{OLD}-001" and http.models() == [MID, OLD]
    with pytest.raises(LLMError) as caught:
        _free(http, tmp_path / "d.jsonl", Ticker(), models=(FLASH, MID)).complete(
            HELLO, max_output_tokens=512, thinking_level="minimal"
        )
    assert caught.value.kind is LLMFailure.BAD_REQUEST and http.models() == [MID, OLD]
    # 값 표에 없는 넘어갈 모델은 만들 때 막지 않고 부를 때 건너뛴다.
    unpriced = LLMSettings(prices=tuple(p for p in DEFAULT_SETTINGS.prices if p.model != FLASH), free_max_retries=0)
    http.script(LITE, 503)
    llm = _free(http, tmp_path / "e.jsonl", Ticker(), models=(LITE, FLASH, MID), settings=unpriced)
    assert llm.complete(HELLO, max_output_tokens=512).model == f"{MID}-001"
    assert http.models()[2:] == [LITE, MID]


def test_daily_quota_mark_uses_the_reserve_time(tmp_path: Path) -> None:
    """하루 한도 표시는 settle이 아닌 reserve의 시각(보낸 때)의 태평양 날짜로 본다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    path = tmp_path / "c.jsonl"
    ledger = CostLedger(path)
    usage = Usage(input_tokens=1, output_tokens=1)
    # 태평양 12-24의 끝(KST 12-25 16:59)에 보내고 태평양 자정을 넘겨 끝맺음.
    sent = dt.datetime(2026, 12, 25, 16, 59, tzinfo=KST)
    ident = ledger.reserve(
        now=sent, caller=CONNECTION_TEST_CALLER, model=FLASH, usage=usage,
        cost=Decimal(0), settings=DEFAULT_SETTINGS, tier="free",  # type: ignore[arg-type]
    )
    ledger.settle(
        ident, now=sent + dt.timedelta(minutes=2), caller=CONNECTION_TEST_CALLER, model=FLASH,
        usage=usage, cost=Decimal(0), over_reserve=False, tier="free",  # type: ignore[arg-type]
        cause=LLMCause.DAILY_QUOTA,
    )
    http = Gemini()
    clock = [dt.datetime(2026, 12, 25, 17, 5, tzinfo=KST)]
    _free(http, path, Ticker(), models=(FLASH, MID), clock=clock).complete(HELLO, max_output_tokens=512)
    assert http.models() == [FLASH]


@pytest.mark.parametrize(
    "body",
    [
        b"<html>Too Many Requests</html>",
        b'{"error": {"code": 429, "details": [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": 5}]}}',
        b'{"error": {"code": 429, "details": "x"}}',
        b'{"error": {"details": [{"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": 7}, 3]}}',
        b"[1, 2]",
        b"[" * 100000,
    ],
)
def test_malformed_429_is_still_an_llm_error(body: bytes) -> None:
    """모양이 틀린 429도 rate_limit인 LLMError이고 원인은 없다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """

    def http(request: HttpRequest) -> HttpResponse:
        return HttpResponse(status=429, body=body)

    with pytest.raises(LLMError) as caught:
        GeminiClient(api_key=PAID_KEY, model=LITE, http=http).complete(HELLO, max_output_tokens=10)
    assert caught.value.kind is LLMFailure.RATE_LIMIT and caught.value.cause is None and caught.value.retryable


def test_paid_daily_quota_is_not_retried(tmp_path: Path) -> None:
    """유료도 하루 한도의 429는 다시 부르지 않는다(리드가 허락함).

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    http = Gemini()
    http.script(LITE, "daily", "daily")
    llm = BudgetedLLM(
        GeminiClient(api_key=PAID_KEY, model=LITE, http=http), settings=DEFAULT_SETTINGS,
        ledger=CostLedger(tmp_path / "c.jsonl"), caller="agent.a", clock=lambda: NOON, sleep=lambda seconds: None,
    )
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=10)
    assert caught.value.cause is LLMCause.DAILY_QUOTA and http.models() == [LITE]



@pytest.mark.parametrize("value", ["²", "1" * 5000, "-1", " 20", "1234567890"])
def test_odd_quota_values_are_ignored(value: str) -> None:
    """quotaValue는 0~9로만 된 9자리까지의 글일 때만 읽고, 그 밖은 버린다(오류가 나지 않는다).

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    body = _quota("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "10s", value)
    assert error_cause(429, body) == (LLMCause.DAILY_QUOTA, 10.0, None)
    assert error_cause(429, _quota("GenerateRequestsPerDayPerProjectPerModel-FreeTier", "1s", "123456789"))[2] == 123456789


def test_sixty_second_delay_moves_on_or_waits_when_last(tmp_path: Path) -> None:
    """기다림이 30초를 넘으면 뒤에 모델이 있을 때 다음 모델로 가고, 뒤에 모델이 없으면 남은 시간 안에서 기다린다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    http.script(LITE, "sixty")
    ticker = Ticker()
    result = _free(http, tmp_path / "c.jsonl", ticker, models=(LITE, FLASH)).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{FLASH}-001" and ticker.slept == []
    http.script(LITE, "sixty")
    last = Ticker()
    result = _free(http, tmp_path / "d.jsonl", last, models=(LITE,)).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{LITE}-001" and last.slept == [60.0]


def test_late_busy_is_retried_once_like_a_timeout(tmp_path: Path) -> None:
    """10초를 넘겨 온 503은 시간 초과처럼 한 모델에서 1번만 다시 부르고 다음 모델로 간다. 빠른 503은 전처럼 더 부른다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """
    http = Gemini()
    ticker = Ticker()
    http.ticker = ticker
    http.script(LITE, "late503", "late503", "late503")
    result = _free(http, tmp_path / "c.jsonl", ticker, models=(LITE, FLASH)).complete(HELLO, max_output_tokens=512)
    assert result.model == f"{FLASH}-001" and http.models() == [LITE, LITE, FLASH]


def test_paid_socket_timeout_text(tmp_path: Path) -> None:
    """유료의 소켓 시간 초과는 "timed out 시간 초과(timeout)"이고 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#43-비용-한도
    """
    calls: list[HttpRequest] = []

    def http(request: HttpRequest) -> HttpResponse:
        calls.append(request)
        raise TimeoutError("read timed out")

    llm = BudgetedLLM(
        GeminiClient(api_key=PAID_KEY, model=LITE, http=http), settings=DEFAULT_SETTINGS,
        ledger=CostLedger(tmp_path / "c.jsonl"), caller="agent.a", clock=lambda: NOON, sleep=lambda seconds: None,
    )
    with pytest.raises(LLMError) as caught:
        llm.complete(HELLO, max_output_tokens=10)
    assert str(caught.value) == "Gemini request failed: timed out 시간 초과(timeout)" and len(calls) == 1
