"""LLM 공급자에 대한 추상 클래스와 메시지·사용량 타입.

주문 경로와 이어지지 않도록 이 모듈은 증권사 연결을 가져오지 않는다.

@doc: knowledge/semantic/design/Connectors.md#4-llm-연결
"""

import enum
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass

from roboframework.market import require_text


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

    def __post_init__(self) -> None:
        for name in ("input_tokens", "output_tokens"):
            if _require_count(getattr(self, name), name) < 0:
                raise ValueError(f"{name} must not be negative")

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
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Completion:
    """LLM 호출 결과.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    text: str
    usage: Usage
    model: str

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise TypeError(f"text must be str, got {type(self.text).__name__}")
        if not isinstance(self.usage, Usage):
            raise TypeError(f"usage must be Usage, got {type(self.usage).__name__}")
        require_text(self.model, "model")


class LLMError(Exception):
    """LLM 호출 실패. 실패한 호출에서도 센 사용량을 담는다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    def __init__(self, message: str, *, usage: Usage | None = None) -> None:
        super().__init__(message)
        self.usage = usage


class LLMClient(ABC):
    """LLM 공급자 하나에 대한 추상 클래스. 구현은 _complete만 채운다.

    @doc: knowledge/semantic/design/Connectors.md#4-llm-연결
    """

    def complete(self, messages: Sequence[Message], *, max_output_tokens: int) -> Completion:
        """메시지를 보내 응답 하나와 사용량을 받는다."""
        checked = tuple(messages)
        if not checked:
            raise ValueError("messages must not be empty")
        for message in checked:
            if not isinstance(message, Message):
                raise TypeError(f"messages must hold Message, got {type(message).__name__}")
        if _require_count(max_output_tokens, "max_output_tokens") <= 0:
            raise ValueError(f"max_output_tokens must be positive, got {max_output_tokens}")
        result = self._complete(checked, max_output_tokens)
        if not isinstance(result, Completion):
            raise LLMError(f"implementation returned {type(result).__name__}, not Completion")
        return result

    @abstractmethod
    def _complete(self, messages: tuple[Message, ...], max_output_tokens: int) -> Completion:
        """공급자를 불러 응답을 받는다. 구현이 채운다."""
