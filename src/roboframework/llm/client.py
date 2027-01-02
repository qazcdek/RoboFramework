"""LLM 공급자에 대한 추상 클래스와 메시지·사용량 타입.

주문 경로와 이어지지 않도록 이 모듈은 증권사 연결과 주문 코드를 가져오지 않는다.

@doc: knowledge/semantic/design/Connectors.md#4-llm-연결
"""

import contextvars
import enum
import json
import math
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from roboframework.llm.settings import LLMTier, ThinkingLevel
from roboframework.market import require_text

# 무료 등급의 클라이언트가 보내도 되는 때의 표시. BudgetedLLM이 허락 목록과 기록을 지난 한 시도 동안만
# 그 안 클라이언트를 담는다. contextvars라 다른 스레드나 다른 클라이언트에 새지 않는다.
_FREE_PASS: contextvars.ContextVar[object | None] = contextvars.ContextVar(
    "roboframework_llm_free_pass", default=None
)


class Role(enum.StrEnum):
    """메시지를 쓴 쪽.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    SYSTEM = "system"
    USER = "user"
    ASSISTANT = "assistant"


@dataclass(frozen=True, slots=True, kw_only=True)
class Message:
    """대화 메시지 하나.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    role: Role
    content: str

    def __post_init__(self) -> None:
        if not isinstance(self.role, Role):
            raise TypeError(f"role must be Role, got {type(self.role).__name__}")
        if not isinstance(self.content, str):
            raise TypeError(f"content must be str, got {type(self.content).__name__}")
        if not self.content:
            raise ValueError("content must not be empty")


def _require_count(value: object, name: str) -> int:
    # bool은 int의 하위 클래스라 따로 막지 않으면 True가 토큰 1개로 세어진다.
    if not isinstance(value, int) or isinstance(value, bool):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    return value


@dataclass(frozen=True, slots=True, kw_only=True)
class Usage:
    """호출 하나가 쓴 토큰 수.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    input_tokens: int
    output_tokens: int
    # input_tokens 가운데 캐시에서 읽은 것, output_tokens 가운데 생각 토큰.
    cached_input_tokens: int = 0
    thought_tokens: int = 0

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens", "cached_input_tokens", "thought_tokens"):
            if _require_count(getattr(self, name), name) < 0:
                raise ValueError(f"{name} must not be negative")
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("cached_input_tokens must not exceed input_tokens")
        if self.thought_tokens > self.output_tokens:
            raise ValueError("thought_tokens must not exceed output_tokens")

    @property
    def total_tokens(self) -> int:
        """입력과 출력 토큰 수의 합."""
        return self.input_tokens + self.output_tokens

    def __add__(self, other: "Usage") -> "Usage":
        if not isinstance(other, Usage):
            return NotImplemented
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cached_input_tokens=self.cached_input_tokens + other.cached_input_tokens,
            thought_tokens=self.thought_tokens + other.thought_tokens,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Completion:
    """LLM 호출 결과.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    text: str
    usage: Usage
    model: str
    # 비용 한도 겉싸개(BudgetedLLM)가 채운다. 답을 낸 시도의 비용 기록 줄 ID와 그 줄의 확정된 원화,
    # 그리고 이 호출이 쓴 모든 줄의 ID(앞서 실패해 다시 부른 시도 포함, 쓴 차례대로)다.
    ledger_id: str | None = None
    cost_krw: Decimal | None = None
    ledger_ids: tuple[str, ...] = ()
    # 이 호출이 쓴 모든 줄의 확정 원화의 합(확정하지 못한 줄은 잡아 둔 원화). cost_krw는 답을 낸 줄 하나의 값이다.
    total_cost_krw: Decimal | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError(f"text must be str, got {type(self.text).__name__}")
        if not isinstance(self.usage, Usage):
            raise TypeError(f"usage must be Usage, got {type(self.usage).__name__}")
        require_text(self.model, "model")
        if self.ledger_id is not None:
            require_text(self.ledger_id, "ledger_id")
        for name in ("cost_krw", "total_cost_krw"):
            value = getattr(self, name)
            if value is not None and (not isinstance(value, Decimal) or not value.is_finite() or value < 0):
                raise ValueError(f"{name} must be a non-negative Decimal")
        if not isinstance(self.ledger_ids, tuple) or not all(isinstance(i, str) and i for i in self.ledger_ids):
            raise TypeError("ledger_ids must be a tuple of non-empty str")


class LLMFailure(enum.StrEnum):
    """LLM 호출 실패의 종류.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    BLOCKED = "blocked"
    TRUNCATED = "truncated"
    EMPTY = "empty"
    RATE_LIMIT = "rate_limit"
    SERVER = "server"
    AUTH = "auth"
    BAD_REQUEST = "bad_request"
    NETWORK = "network"
    MALFORMED = "malformed"
    BUDGET = "budget"
    LEDGER = "ledger"
    NOT_ALLOWED = "not_allowed"
    UNKNOWN = "unknown"


class LLMCause(enum.StrEnum):
    """실패의 원인을 우리가 고른 낱말로 나눈 것. 공급자의 글을 옮기지 않고 이것으로 알린다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    BUSY = "busy"
    DAILY_QUOTA = "daily_quota"
    MINUTE_QUOTA = "minute_quota"
    TIMEOUT = "timeout"


class LLMLimit(enum.StrEnum):
    """한도에 걸려 부르지 않은 실패의 한도 종류. 부르는 쪽이 분, 하루, 돈의 한도를 나눈다.

    @doc: knowledge/semantic/design/Connectors.md#481-무료의-다시-부르기와-모델-넘기기
    """

    MINUTE = "minute"
    DAY = "day"
    MONEY = "money"


_CAUSE_WORDS = {
    LLMCause.BUSY: "붐빔",
    LLMCause.DAILY_QUOTA: "하루 한도",
    LLMCause.MINUTE_QUOTA: "분 한도",
    LLMCause.TIMEOUT: "시간 초과",
}


def cause_label(cause: LLMCause | None) -> str:
    """원인을 글에 넣는 꼴("붐빔(busy)"). 원인이 없으면 빈 글.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """
    return "" if cause is None else f"{_CAUSE_WORDS[cause]}({cause.value})"


class LLMError(Exception):
    """LLM 호출 실패. 실패한 호출에서도 센 사용량과 종류, 다시 불러도 되는지, 답을 잃었는지를 담는다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    def __init__(
        self,
        message: str,
        *,
        usage: Usage | None = None,
        kind: LLMFailure | str = LLMFailure.UNKNOWN,
        retryable: bool = False,
        lost: bool = False,
        cause: LLMCause | str | None = None,
        retry_after_seconds: float | None = None,
        limit: LLMLimit | str | None = None,
    ) -> None:
        super().__init__(message)
        if usage is not None and not isinstance(usage, Usage):
            raise TypeError(f"usage must be Usage, got {type(usage).__name__}")
        self.usage = usage
        self.kind = LLMFailure(kind)
        self.retryable = bool(retryable)
        self.lost = bool(lost)
        self.cause = None if cause is None else LLMCause(cause)
        self.retry_after_seconds = retry_after_seconds
        # 한도의 종류. 주지 않으면 원인에서 정한다(분 한도는 minute, 하루 한도는 day). 한도가 아니면 None.
        if limit is None and self.cause is LLMCause.MINUTE_QUOTA:
            limit = LLMLimit.MINUTE
        elif limit is None and self.cause is LLMCause.DAILY_QUOTA:
            limit = LLMLimit.DAY
        self.limit = None if limit is None else LLMLimit(limit)
        # 비용 한도 겉싸개가 채운다: 이 호출이 쓴 비용 기록 줄의 ID(쓴 차례대로)와 마지막 줄의 ID.
        # 기록에 잡기 전에 거절되었으면 비어 있다.
        self.ledger_ids: tuple[str, ...] = ()
        self.ledger_id: str | None = None
        # 그 줄들의 확정 원화의 합(확정하지 못한 줄은 잡아 둔 원화). 기록 전에 거절되면 0.
        self.total_cost_krw = Decimal(0)


class LLMBudgetError(LLMError):
    """비용 한도를 넘거나 비용 기록을 읽고 쓰지 못해 부르지 않은 실패.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """


# 시간 한도의 위쪽 끝(초). 이보다 긴 한도는 실수로 보고 받지 않는다.
# @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
MAX_TIMEOUT_SECONDS = 3600.0


def _seconds(value: object, name: str) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a number of seconds, got {type(value).__name__}")
    if not math.isfinite(value) or value <= 0 or value > MAX_TIMEOUT_SECONDS:
        raise ValueError(f"{name} must be more than 0 and at most {MAX_TIMEOUT_SECONDS:g} seconds")
    return float(value)


@dataclass(frozen=True, slots=True, kw_only=True)
class CallOptions:
    """부를 때 주는 인자: 한 시도와 전체의 시간 한도, JSON 답의 스키마, 생각의 깊이. 모두 없으면 지금과 같다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    timeout_seconds: float | None = None
    total_timeout_seconds: float | None = None
    # JSON 글로 바꾼 스키마. 같은 값이 바뀌지 않게 글로 둔다.
    response_schema_json: str | None = None
    thinking_level: ThinkingLevel | None = None

    @classmethod
    def build(
        cls,
        *,
        timeout_seconds: object = None,
        total_timeout_seconds: object = None,
        response_schema: object = None,
        thinking_level: object = None,
    ) -> "CallOptions":
        """인자를 검사해 만든다. 틀린 타입은 TypeError, 틀린 값은 ValueError."""
        schema = None
        if response_schema is not None:
            if not isinstance(response_schema, Mapping):
                raise TypeError("response_schema must be a mapping")
            try:
                # 칸의 차례를 준 대로 둔다(까닭을 먼저 쓰게 하는 스키마처럼 차례가 뜻을 가질 수 있다).
                schema = json.dumps(response_schema, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError):
                raise TypeError("response_schema must hold JSON values only") from None
        level = None
        if thinking_level is not None:
            if isinstance(thinking_level, str) and thinking_level in ThinkingLevel._value2member_map_:
                level = ThinkingLevel(thinking_level)
            else:
                raise ValueError("thinking_level must be minimal, low, medium, high or xhigh")
        return cls(
            timeout_seconds=_seconds(timeout_seconds, "timeout_seconds"),
            total_timeout_seconds=_seconds(total_timeout_seconds, "total_timeout_seconds"),
            response_schema_json=schema,
            thinking_level=level,
        )

    @property
    def response_schema(self) -> object:
        """스키마(새로 읽은 dict) 또는 None."""
        return None if self.response_schema_json is None else json.loads(self.response_schema_json)

    @property
    def attempt_timeout(self) -> float | None:
        """한 시도에 쓸 한도: 주어진 둘 가운데 짧은 것. 둘 다 없으면 None."""
        given = [value for value in (self.timeout_seconds, self.total_timeout_seconds) if value is not None]
        return min(given) if given else None


class LLMClient(ABC):
    """LLM 공급자 하나에 대한 추상 클래스. 구현은 _complete만 채운다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    # 부를 모델 이름. 비용 한도가 값 표에서 찾는다. 구현이 정한다.
    model: str = "unknown"

    @property
    def tier(self) -> LLMTier:
        """이 클라이언트가 쓰는 키의 등급. 기본은 유료이고, 무료 키를 쓰는 구현이 바꾼다.

        @doc: knowledge/semantic/design/Connectors.md#48-무료-등급
        """
        return LLMTier.PAID

    @property
    def default_timeout_seconds(self) -> float | None:
        """한 시도의 한도를 주지 않았을 때 구현이 쓰는 시간(초). 모르면 None.

        @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
        """
        return None

    def accepts_thinking_level(self, level: "ThinkingLevel") -> bool:
        """이 모델이 그 생각 수준을 받는다고 알고 있는가. 모르면 False(기본 생각 수준을 보내지 않는다).

        @doc: knowledge/semantic/design/Connectors.md#44-설정
        """
        return False

    def check_options(self, options: "CallOptions") -> None:
        """보내기 전에 알 수 있는 틀린 인자를 거절한다. 기본은 아무것도 하지 않는다.

        @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
        """

    def complete(
        self,
        messages: Sequence[Message],
        *,
        max_output_tokens: int,
        timeout_seconds: float | None = None,
        total_timeout_seconds: float | None = None,
        response_schema: Mapping[str, object] | None = None,
        thinking_level: ThinkingLevel | str | None = None,
    ) -> Completion:
        """메시지를 보내 응답 하나와 사용량을 받는다. 뒤의 넷을 주지 않으면 지금과 같다."""
        checked = tuple(messages)
        if not checked:
            raise ValueError("messages must not be empty")
        for message in checked:
            if not isinstance(message, Message):
                raise TypeError(f"messages must hold Message, got {type(message).__name__}")
        if _require_count(max_output_tokens, "max_output_tokens") <= 0:
            raise ValueError(f"max_output_tokens must be positive, got {max_output_tokens}")
        options = CallOptions.build(
            timeout_seconds=timeout_seconds,
            total_timeout_seconds=total_timeout_seconds,
            response_schema=response_schema,
            thinking_level=thinking_level,
        )
        result = self._complete(checked, max_output_tokens, options)
        if not isinstance(result, Completion):
            raise LLMError(f"implementation returned {type(result).__name__}, not Completion")
        return result

    @abstractmethod
    def _complete(
        self, messages: tuple[Message, ...], max_output_tokens: int, options: CallOptions
    ) -> Completion:
        """공급자를 불러 응답을 받는다. 구현이 채운다."""
