"""LLM 연결. 추상 모듈, Gemini 구현, 비용 한도, 설정의 공개 심볼을 다시 내보낸다.

@doc: knowledge/semantic/design/Connectors.md#2-패키지-구조
"""

from roboframework.llm.budget import BudgetedLLM, CostLedger, Spent, create_llm
from roboframework.llm.client import (
    Completion,
    LLMBudgetError,
    LLMClient,
    LLMError,
    LLMFailure,
    Message,
    Role,
    Usage,
)
from roboframework.llm.gemini import GeminiClient
from roboframework.llm.settings import DEFAULT_SETTINGS, LLMSettings, ModelPrice, load_settings

__all__ = [
    "DEFAULT_SETTINGS",
    "BudgetedLLM",
    "Completion",
    "CostLedger",
    "GeminiClient",
    "LLMBudgetError",
    "LLMClient",
    "LLMError",
    "LLMFailure",
    "LLMSettings",
    "Message",
    "ModelPrice",
    "Role",
    "Spent",
    "Usage",
    "create_llm",
    "load_settings",
]
