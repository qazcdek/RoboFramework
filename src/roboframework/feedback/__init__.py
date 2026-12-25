"""텔레그램 피드백의 순수 함수: 변경의 모양과 검사, 가리기, 시스템 글, 메시지, 조정 파일에 줄 값.

LLM과 텔레그램을 부르지 않고, broker·risk·trading을 가져오지 않는다.

@doc: knowledge/semantic/design/EngineFeedback.md#12-피드백-패키지
"""

from roboframework.feedback.caps import approved_buys, buy_caps
from roboframework.feedback.change import (
    RESPONSE_SCHEMA,
    max_changes,
    response_schema,
    Change,
    ChangeError,
    Interpretation,
    PlanOrder,
    Refusal,
    parse_answer,
    plan_orders,
)
from roboframework.feedback.mask import MASK, MaskedText, clean_text, mask_text, mask_texts
from roboframework.feedback.message import (
    ChangeLine,
    change_lines,
    confirm_original_message,
    display_text,
    no_answer_notice,
    revision_message,
    skip_message,
)
from roboframework.feedback.prompt import SYSTEM_PROMPT, build_messages, masked_for, masked_joined

__all__ = [
    "MASK",
    "RESPONSE_SCHEMA",
    "SYSTEM_PROMPT",
    "Change",
    "ChangeError",
    "ChangeLine",
    "Interpretation",
    "MaskedText",
    "PlanOrder",
    "Refusal",
    "approved_buys",
    "build_messages",
    "buy_caps",
    "change_lines",
    "clean_text",
    "confirm_original_message",
    "display_text",
    "mask_text",
    "mask_texts",
    "masked_for",
    "masked_joined",
    "max_changes",
    "no_answer_notice",
    "parse_answer",
    "plan_orders",
    "response_schema",
    "revision_message",
    "skip_message",
]
