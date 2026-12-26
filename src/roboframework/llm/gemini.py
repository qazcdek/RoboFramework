"""Gemini API(generateContent)로 LLMClient를 구현한다. 표준 라이브러리만 쓴다.

키는 머리 x-goog-api-key로만 보내고 주소, 오류 글, 로그, repr에 넣지 않는다.

@doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
"""

import http.client
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field

from roboframework.llm.client import (
    _FREE_PASS,
    CallOptions,
    Completion,
    LLMCause,
    LLMClient,
    LLMError,
    LLMFailure,
    Message,
    Role,
    ThinkingLevel,
    Usage,
    cause_label,
)
from roboframework.llm.settings import LLMTier, require_model_name, require_tier
from roboframework.marketdata.http import _HeldRequest, _Lifeline, open_without_redirects

# 유료 키와 무료 등급 키의 이름. 한 등급은 다른 등급의 이름을 읽지 않는다.
# @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
KEY_NAME = "GEMINI_API_KEY"
# @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
FREE_KEY_NAME = "GEMINI_FREE_API_KEY"


def agent_key_names() -> frozenset[str]:
    """에이전트 키 보관소에 들어도 되는 Gemini 키의 이름(유료와 무료). 이름만 주고 값은 주지 않는다.

    무료 키를 누가 쓰는지는 이 집합이 아니라 무료 등급의 허락 목록이 정한다.

    @doc: knowledge/semantic/design/Connectors.md#47-만드는-함수
    """
    return frozenset({KEY_NAME, FREE_KEY_NAME})
DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/"
_FULL = frozenset({ThinkingLevel.MINIMAL, ThinkingLevel.LOW, ThinkingLevel.MEDIUM, ThinkingLevel.HIGH})
# 모델마다 받는 생각의 깊이(생각 문서의 표, 2026-12-25에 봄). 표에 없는 모델은 공급자의 답을 따른다.
# @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
THINKING_LEVELS: dict[str, frozenset[ThinkingLevel]] = {
    "gemini-3.8-flash": frozenset({ThinkingLevel.LOW, ThinkingLevel.MEDIUM, ThinkingLevel.HIGH}),
    "gemini-3.6-flash": _FULL,
    "gemini-3.5-flash-lite": _FULL,
    "gemini-3.1-flash-lite": _FULL,
}
_CODE = re.compile(r"[A-Za-z0-9_]{1,64}")
_TRUNCATED = {"MAX_TOKENS", "CONTINUATION"}
_TIMED_OUT = "timed out"
# 첫 바이트를 기다리는 timeout_seconds에 더해, 본문을 다 받는 데 주는 시간.
# @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
BODY_SECONDS = 60.0


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpRequest:
    """보낼 HTTP 요청. 머리에 키가 있으므로 repr에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """

    method: str
    url: str
    headers: Mapping[str, str] = field(default_factory=dict, repr=False)
    body: bytes | None = field(default=None, repr=False)
    timeout_seconds: float = 120
    # 이름 찾기부터 본문을 다 받을 때까지의 한도. None이면 timeout_seconds + BODY_SECONDS.
    total_seconds: float | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class HttpResponse:
    """받은 HTTP 응답.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """

    status: int
    body: bytes = field(repr=False)


def urllib_http(request: HttpRequest) -> HttpResponse:
    """urllib로 요청을 보낸다. 3xx를 따라가지 않고, HTTP 오류 상태와 3xx도 응답으로 돌려준다.

    연결 실패는 OSError 등을 그대로 낸다. 전체 한도(total_seconds)를 넘으면 연결을 끊고 TimeoutError다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    total = request.total_seconds
    if total is None:
        total = request.timeout_seconds + BODY_SECONDS
    lifeline = _Lifeline()
    box: list[HttpResponse | BaseException] = []

    def run() -> None:
        try:
            box.append(_exchange(request, lifeline))
        except BaseException as error:  # 부른 쪽 스레드에서 그대로 다시 낸다.
            box.append(error)

    worker = threading.Thread(target=run, name="gemini-http", daemon=True)
    worker.start()
    done: list[HttpResponse | BaseException] = []
    try:
        worker.join(total)
        # 한 번만 정한다. 끊은 뒤에 온 본문은 잘린 것일 수 있어 쓰지 않는다.
        done = box[:]
    finally:
        if not done:
            lifeline.cut()
    if not done:
        raise TimeoutError(f"no complete answer within {total:g} s")
    result = done[0]
    if isinstance(result, BaseException):
        raise result
    return result


def _exchange(request: HttpRequest, lifeline: _Lifeline) -> HttpResponse:
    outgoing = _HeldRequest(
        request.url, data=request.body, headers=dict(request.headers), method=request.method
    )
    outgoing.lifeline = lifeline
    try:
        # redirect를 따라가지 않는 처리기는 연결들이 함께 쓴다(marketdata.http).
        with open_without_redirects(outgoing, request.timeout_seconds) as response:
            return HttpResponse(status=response.status, body=response.read())
    except urllib.error.HTTPError as error:
        with error:
            return HttpResponse(status=error.code, body=error.read())


def _int(value: object, name: str) -> int:
    if value is None:
        return 0
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ValueError(f"usageMetadata.{name} is not a count")
    return value


def usage_from(metadata: object) -> Usage | None:
    """usageMetadata를 Usage로 바꾼다. 없으면 None, 모양이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    if metadata is None:
        return None
    if not isinstance(metadata, dict):
        raise ValueError("usageMetadata is not an object")
    prompt = _int(metadata.get("promptTokenCount"), "promptTokenCount")
    cached = _int(metadata.get("cachedContentTokenCount"), "cachedContentTokenCount")
    tool = _int(metadata.get("toolUsePromptTokenCount"), "toolUsePromptTokenCount")
    candidates = _int(metadata.get("candidatesTokenCount"), "candidatesTokenCount")
    thoughts = _int(metadata.get("thoughtsTokenCount"), "thoughtsTokenCount")
    total = _int(metadata.get("totalTokenCount"), "totalTokenCount")
    input_tokens = prompt + tool
    output_tokens = candidates + thoughts
    # 합이 모자라면 남는 것을 출력 값으로 넉넉히 센다.
    output_tokens += max(0, total - input_tokens - output_tokens)
    return Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=min(cached, input_tokens),
        thought_tokens=thoughts,
    )


def _counted(metadata: object) -> bool:
    # 글이 있는 답의 셈을 믿을 수 있는지: 입력과 출력(후보) 토큰 칸이 있고 둘 다 0보다 크다.
    if not isinstance(metadata, dict):
        return False
    counts = (metadata.get("promptTokenCount"), metadata.get("candidatesTokenCount"))
    return all(isinstance(value, int) and not isinstance(value, bool) and value > 0 for value in counts)


def _error_code(body: bytes) -> str | None:
    # 공급자의 오류 글은 요청을 되풀이할 수 있어 넣지 않고, 코드만 꺼낸다.
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    error = data.get("error") if isinstance(data, dict) else None
    if not isinstance(error, dict):
        return None
    for name in ("status", "code"):
        value = error.get(name)
        if isinstance(value, str) and _CODE.fullmatch(value):
            return value
    return None


_QUOTA_FAILURE = "type.googleapis.com/google.rpc.QuotaFailure"
_RETRY_INFO = "type.googleapis.com/google.rpc.RetryInfo"
# 하루 한도의 수는 0~9로만 된 짧은 숫자(9자리까지)일 때만 읽는다("²"나 아주 긴 숫자는 버린다).
_QUOTA_VALUE = re.compile(r"[0-9]{1,9}")
_DELAY = re.compile(r"(\d+(?:\.\d+)?)s")


def error_cause(status: int, body: bytes) -> tuple[LLMCause | None, float | None, int | None]:
    """오류 응답의 정해진 칸으로 원인, 다시 불러도 되는 때까지의 초, 하루 한도의 수를 꺼낸다.

    503은 붐빔이다. 429는 QuotaFailure의 quotaId로 하루 한도와 분 한도를 나누고, RetryInfo의
    retryDelay를 읽는다. 공급자의 글(message)은 보지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """
    if status == 503:
        return LLMCause.BUSY, None, None
    if status != 429:
        return None, None, None
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, None, None
    error = data.get("error") if isinstance(data, dict) else None
    details = error.get("details") if isinstance(error, dict) else None
    cause = None
    delay = None
    limit = None
    for detail in details if isinstance(details, list) else []:
        if not isinstance(detail, dict):
            continue
        if detail.get("@type") == _QUOTA_FAILURE:
            violations = detail.get("violations")
            for violation in violations if isinstance(violations, list) else []:
                if not isinstance(violation, dict):
                    continue
                quota = violation.get("quotaId")
                if not isinstance(quota, str):
                    continue
                if "PerDay" in quota:
                    cause = LLMCause.DAILY_QUOTA
                    value = violation.get("quotaValue")
                    if isinstance(value, str) and _QUOTA_VALUE.fullmatch(value):
                        limit = int(value)
                elif "PerMinute" in quota and cause is None:
                    cause = LLMCause.MINUTE_QUOTA
        elif detail.get("@type") == _RETRY_INFO:
            text = detail.get("retryDelay")
            match = _DELAY.fullmatch(text) if isinstance(text, str) else None
            if match:
                delay = float(match.group(1))
    return cause, delay, limit


class GeminiClient(LLMClient):
    """Gemini의 generateContent를 부르는 LLMClient.

    @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        tier: LLMTier | str = LLMTier.PAID,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        timeout_seconds: float = 120,
        base_url: str = DEFAULT_BASE_URL,
    ) -> None:
        if not isinstance(api_key, str):
            raise TypeError(f"api_key must be str, got {type(api_key).__name__}")
        if not api_key or api_key != api_key.strip():
            raise ValueError("api_key must be non-empty without surrounding spaces")
        if http is not None and not callable(http):
            raise TypeError(f"http must be callable, got {type(http).__name__}")
        if isinstance(timeout_seconds, bool) or not isinstance(timeout_seconds, (int, float)):
            raise TypeError("timeout_seconds must be a number")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        if not isinstance(base_url, str) or not base_url.startswith("https://"):
            raise ValueError("base_url must start with https://")
        self.model = require_model_name(model)
        self._tier = require_tier(tier)
        self._api_key = api_key
        self._http = http or urllib_http
        self._timeout = float(timeout_seconds)
        self._base_url = base_url if base_url.endswith("/") else base_url + "/"

    @classmethod
    def from_env(
        cls,
        model: str,
        *,
        tier: LLMTier | str = LLMTier.PAID,
        lookup: Callable[[str], str | None] | None = None,
        **options: object,
    ) -> "GeminiClient":
        """그 등급의 키 하나만 get_secret으로 읽어 만든다(유료 GEMINI_API_KEY, 무료 GEMINI_FREE_API_KEY).

        @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
        @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
        """
        name_tier = require_tier(tier)
        name = FREE_KEY_NAME if name_tier is LLMTier.FREE else KEY_NAME
        if lookup is None:
            from roboframework.secrets import get_secret

            lookup = get_secret
        if not callable(lookup):
            raise TypeError("lookup must be callable")
        failure = None
        try:
            key = lookup(name)
        except Exception as error:
            failure = type(error).__name__
        # 원인 예외의 글에 값이 있을 수 있으므로 이름만 넣고 except 밖에서 낸다.
        if failure is not None:
            raise LLMError(f"cannot read {name}: {failure}", kind=LLMFailure.AUTH)
        if not isinstance(key, str) or not key.strip():
            raise LLMError(f"{name} is not set", kind=LLMFailure.AUTH)
        return cls(api_key=key.strip(), model=model, tier=name_tier, **options)  # type: ignore[arg-type]

    def __repr__(self) -> str:
        if self._tier is LLMTier.FREE:
            return f"GeminiClient(model={self.model!r}, tier='free')"
        return f"GeminiClient(model={self.model!r})"

    def request_body(
        self,
        messages: tuple[Message, ...],
        max_output_tokens: int,
        options: CallOptions | None = None,
    ) -> dict[str, object]:
        """보낼 JSON 본문을 만든다. options가 없거나 비었으면 넣기 전과 같다."""
        system = [message.content for message in messages if message.role is Role.SYSTEM]
        contents = [
            {
                "role": "model" if message.role is Role.ASSISTANT else "user",
                "parts": [{"text": message.content}],
            }
            for message in messages
            if message.role is not Role.SYSTEM
        ]
        if not contents:
            raise ValueError("messages must hold a user or assistant message")
        config: dict[str, object] = {"maxOutputTokens": max_output_tokens}
        if options is not None and options.response_schema_json is not None:
            config["responseMimeType"] = "application/json"
            config["responseJsonSchema"] = options.response_schema
        if options is not None and options.thinking_level is not None:
            config["thinkingConfig"] = {"thinkingLevel": options.thinking_level.value.upper()}
        body: dict[str, object] = {"contents": contents, "generationConfig": config}
        if system:
            body["systemInstruction"] = {"parts": [{"text": "\n".join(system)}]}
        return body

    @property
    def default_timeout_seconds(self) -> float | None:
        """한 시도의 한도를 주지 않았을 때 쓰는 시간(만들 때의 timeout_seconds).

        @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
        """
        return self._timeout

    @property
    def tier(self) -> LLMTier:
        """이 클라이언트의 키 등급. 만들 때 정하고 바뀌지 않는다.

        @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
        """
        return self._tier

    def _complete(
        self, messages: tuple[Message, ...], max_output_tokens: int, options: CallOptions
    ) -> Completion:
        # 무료 키는 허락 목록과 기록을 지난 BudgetedLLM의 한 시도 안에서만 보낸다.
        if self._tier is LLMTier.FREE and _FREE_PASS.get() is not self:
            raise LLMError(
                "a free tier GeminiClient sends only through create_llm; not calling the LLM",
                kind=LLMFailure.NOT_ALLOWED,
            )
        self.check_options(options)
        body = json.dumps(self.request_body(messages, max_output_tokens, options)).encode("utf-8")
        timeout = options.timeout_seconds or self._timeout
        wall = options.attempt_timeout
        model_path = urllib.parse.quote(self.model, safe="")
        request = HttpRequest(
            method="POST",
            url=f"{self._base_url}models/{model_path}:generateContent",
            headers={"Content-Type": "application/json", "x-goog-api-key": self._api_key},
            body=body,
            timeout_seconds=min(timeout, wall) if wall is not None else timeout,
            total_seconds=wall,
        )
        if wall is None:
            response, failure = self._send(request)
        else:
            response, failure = self._send_within(request, wall)
        if failure is not None or not isinstance(response, HttpResponse):
            # 요청이 닿았는지 모르므로 다시 부르지 않고, 사용량을 모른다(lost).
            what = failure or f"http returned {type(response).__name__}"
            timed_out = failure is not None and failure.startswith(_TIMED_OUT)
            cause = LLMCause.TIMEOUT if timed_out else None
            suffix = f" {cause_label(cause)}" if cause else ""
            raise LLMError(
                f"Gemini request failed: {what}{suffix}",
                kind=LLMFailure.NETWORK,
                lost=True,
                cause=cause,
            )
        return self._read(response)

    def check_options(self, options: CallOptions) -> None:
        """보내기 전에 알 수 있는 틀린 인자를 거절한다. 모델 표가 받지 않는 생각 값은 bad_request.

        @doc: knowledge/semantic/design/Connectors.md#42-gemini-구현
        """
        level = options.thinking_level
        supported = THINKING_LEVELS.get(self.model)
        if level is not None and supported is not None and level not in supported:
            raise LLMError(
                f"model {self.model} does not accept thinking level {level}; not calling the LLM",
                kind=LLMFailure.BAD_REQUEST,
            )

    def accepts_thinking_level(self, level: ThinkingLevel) -> bool:
        """모델 표(THINKING_LEVELS)에 있고 그 수준을 받으면 True. 표에 없는 모델은 False.

        @doc: knowledge/semantic/design/Connectors.md#44-설정
        """
        supported = THINKING_LEVELS.get(self.model)
        return supported is not None and level in supported

    def with_model(self, model: str) -> "GeminiClient":
        """같은 키, 등급, http, 시간으로 다른 모델을 부르는 클라이언트. 무료 모델 넘기기에 쓴다.

        @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
        """
        return GeminiClient(
            api_key=self._api_key,
            model=model,
            tier=self._tier,
            http=self._http,
            timeout_seconds=self._timeout,
            base_url=self._base_url,
        )

    def _send(self, request: HttpRequest) -> tuple[object, str | None]:
        try:
            return self._http(request), None
        except (OSError, http.client.HTTPException) as error:
            if isinstance(error, TimeoutError) or isinstance(getattr(error, "reason", None), TimeoutError):
                return None, _TIMED_OUT
            return None, type(error).__name__
        except Exception as error:
            return None, type(error).__name__

    def _send_within(self, request: HttpRequest, seconds: float) -> tuple[object, str | None]:
        # urllib의 시간 초과는 한 번의 읽기마다라 벽시계 한도는 따로 지킨다.
        # http 함수는 다른 스레드에서 돈다. 맥락 변수를 넘기지 않는다(Connectors.md 4.8).
        box: list[tuple[object, str | None]] = []
        worker = threading.Thread(target=lambda: box.append(self._send(request)), daemon=True)
        worker.start()
        worker.join(seconds)
        if not box:
            return None, f"{_TIMED_OUT} after {seconds:g} s"
        return box[0]

    def _read(self, response: HttpResponse) -> Completion:
        status = response.status
        if status != 200:
            code = _error_code(response.body)
            cause, delay, limit = error_cause(status, response.body)
            label = f"Gemini HTTP {status}" + (f" {code}" if code else "")
            if cause is not None:
                label += f" {cause_label(cause)}" + (f" limit {limit}" if limit is not None else "")
            if status == 429:
                # 하루 한도는 다시 불러도 안 된다.
                raise LLMError(
                    label,
                    kind=LLMFailure.RATE_LIMIT,
                    retryable=cause is not LLMCause.DAILY_QUOTA,
                    cause=cause,
                    retry_after_seconds=delay,
                )
            if status >= 500:
                raise LLMError(
                    label, kind=LLMFailure.SERVER, retryable=True, lost=True, cause=cause
                )
            if status in (401, 403):
                raise LLMError(label, kind=LLMFailure.AUTH)
            if 300 <= status < 400:
                # 따라가지 않은 3xx. 공급자가 처리하지 않았으므로 값이 들지 않는다.
                raise LLMError(f"{label} redirect not followed", kind=LLMFailure.BAD_REQUEST)
            raise LLMError(label, kind=LLMFailure.BAD_REQUEST)
        try:
            data = json.loads(response.body)
            if not isinstance(data, dict):
                raise ValueError("response is not an object")
            usage = usage_from(data.get("usageMetadata"))
            if usage is not None and usage.total_tokens == 0:
                # {}이거나 모두 0인 사용량은 셈이 아니다. 모르는 것으로 두어 잡아 둔 만큼 센다.
                usage = None
        except (ValueError, UnicodeDecodeError, TypeError, RecursionError):
            raise LLMError(
                "Gemini response is malformed", kind=LLMFailure.MALFORMED, lost=True
            ) from None
        return self._result(data, usage, _counted(data.get("usageMetadata")))

    def _result(self, data: dict[str, object], usage: Usage | None, counted: bool) -> Completion:
        # 200은 공급자가 처리한 답이라 값이 들었을 수 있다. 사용량이 없으면 모르는 것이므로 lost로 둔다.
        lost = usage is None
        feedback = data.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            reason = feedback.get("blockReason")
            label = reason if isinstance(reason, str) and _CODE.fullmatch(reason) else "unknown"
            raise LLMError(
                f"Gemini blocked the prompt: {label}", kind=LLMFailure.BLOCKED, usage=usage, lost=lost
            )
        candidates = data.get("candidates")
        if not isinstance(candidates, list) or not candidates:
            raise LLMError(
                "Gemini returned no candidates", kind=LLMFailure.EMPTY, usage=usage, lost=lost
            )
        first = candidates[0]
        if not isinstance(first, dict):
            raise LLMError(
                "Gemini response is malformed", kind=LLMFailure.MALFORMED, usage=usage, lost=lost
            )
        content = first.get("content")
        parts = content.get("parts") if isinstance(content, dict) else None
        texts = []
        if isinstance(parts, list):
            for part in parts:
                if isinstance(part, dict) and part.get("thought") is not True:
                    text = part.get("text")
                    if isinstance(text, str):
                        texts.append(text)
        text = "".join(texts)
        if text.strip() and not counted:
            # 글이 있는데 입력이나 출력 토큰이 0이거나 칸이 없으면 셈을 믿을 수 없다. 끝난 까닭과 상관없이
            # 성공이 아니고, 사용량을 모르는 것(잡아 둔 만큼)으로 센다.
            raise LLMError(
                "Gemini response has text but no usable token counts",
                kind=LLMFailure.MALFORMED,
                lost=True,
            )
        reason = first.get("finishReason")
        label = reason if isinstance(reason, str) and _CODE.fullmatch(reason) else "unknown"
        if reason != "STOP":
            kind = LLMFailure.TRUNCATED if reason in _TRUNCATED else LLMFailure.BLOCKED
            raise LLMError(f"Gemini stopped: {label}", kind=kind, usage=usage, lost=lost)
        if not text.strip():
            raise LLMError("Gemini returned no text", kind=LLMFailure.EMPTY, usage=usage, lost=lost)
        if usage is None:
            # 성공한 답에 사용량이 없으면 셀 수 없으므로 성공으로 돌려주지 않는다.
            raise LLMError("Gemini response has no usageMetadata", kind=LLMFailure.MALFORMED, lost=True)
        version = data.get("modelVersion")
        model = version if isinstance(version, str) and version.strip() else self.model
        return Completion(text=text, usage=usage, model=model)
