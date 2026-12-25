"""LLM 연결. 추상 모듈, Gemini 구현, 비용 한도, 설정의 공개 심볼을 다시 내보낸다.

@doc: knowledge/semantic/design/Connectors.md#2-패키지-구조
"""

from roboframework.llm.budget import (
    FREE_TIER_CALLERS,
    BudgetedLLM,
    CostLedger,
    SpendReader,
    Spent,
    create_llm,
    open_spend_source,
)
from roboframework.llm.client import (
    CallOptions,
    Completion,
    LLMBudgetError,
    LLMClient,
    LLMError,
    LLMFailure,
    LLMLimit,
    Message,
    Role,
    ThinkingLevel,
    Usage,
)
from roboframework.llm.gemini import GeminiClient, agent_key_names
from roboframework.llm.settings import (
    DEFAULT_SETTINGS,
    GroupLimit,
    LLMSettings,
    LLMTier,
    ModelPrice,
    load_settings,
)

__all__ = [
    "DEFAULT_SETTINGS",
    "FREE_TIER_CALLERS",
    "BudgetedLLM",
    "CallOptions",
    "Completion",
    "CostLedger",
    "GeminiClient",
    "GroupLimit",
    "LLMBudgetError",
    "LLMClient",
    "LLMError",
    "LLMFailure",
    "LLMLimit",
    "LLMSettings",
    "LLMTier",
    "Message",
    "ModelPrice",
    "Role",
    "SpendReader",
    "Spent",
    "ThinkingLevel",
    "Usage",
    "agent_key_names",
    "create_llm",
    "load_settings",
    "open_spend_source",
]
