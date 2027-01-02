"""매매 서비스가 피드백 서비스의 해석 결과를 다시 검사하는 함수(3.3의 정본 검사).

@doc: knowledge/semantic/design/EngineFeedback.md#138-다시-검사
"""

import json
from collections.abc import Sequence

from roboframework.feedback.change import (
    CHANGE_FORMAT,
    CHANGE_FORMAT_VERSION,
    ChangeError,
    Interpretation,
    parse_answer,
)
from roboframework.feedback.files import FeedbackContext, InboxText, Interpreted, context_sha256, interpreted_record
from roboframework.feedback.mask import MASK
from roboframework.feedback.prompt import masked_for, masked_joined


def recheck_interpreted(
    item: Interpreted, *, context: FeedbackContext, texts: Sequence[InboxText]
) -> Interpretation:
    """해석 결과를 믿지 않고 다시 본다. 맞으면 caps.buy_caps와 메시지 함수에 넘길 Interpretation이다.

    - status가 ok이고, 날짜와 주문 목록의 SHA-256이 그날의 목록(context)과 같다.
    - texts(받은 글의 원문)의 update_id가 결과의 update_ids와 같다.
    - 변경과 인용을 답의 모양으로 다시 써서 parse_answer와 같은 규칙(ref, op, 변경의 수, 칸)으로 본다.
      인용은 받은 글을 다시 가린 것(masked_for)에 대고, 하나라도 들어 있지 않으면 어긋난 것이다.
    - masked는 다시 가린 글에서 스스로 셈해 결과와 같아야 한다.

    하나라도 어긋나면 ChangeError다(매매 서비스는 원래 안 확인을 보낸다).

    @doc: knowledge/semantic/design/EngineFeedback.md#138-다시-검사
    """
    if not isinstance(item, Interpreted) or not isinstance(context, FeedbackContext):
        raise TypeError("item must be Interpreted and context FeedbackContext")
    if item.status != "ok":
        raise ChangeError("result is not ok")
    if item.day != context.day:
        raise ChangeError("result is for another day")
    if item.context_sha256 != context_sha256(context):
        raise ChangeError("result was made from another order list")
    ordered = sorted(texts, key=lambda text: text.update_id)
    if not all(isinstance(text, InboxText) and text.day == item.day for text in ordered):
        raise ChangeError("texts must be InboxText of the same day")
    if tuple(text.update_id for text in ordered) != item.update_ids:
        raise ChangeError("texts do not match the result's update_ids")
    joined = masked_joined(masked_for(context.orders, [text.text for text in ordered]))
    record = interpreted_record(item)
    answer = json.dumps(
        {
            "format": CHANGE_FORMAT,
            "format_version": CHANGE_FORMAT_VERSION,
            "changes": record["changes"],
            "not_understood": record["not_understood"],
            "refused": record["refused"],
        },
        ensure_ascii=False,
    )
    parsed = parse_answer(answer, orders=context.orders, masked_text=joined)
    if parsed.dropped_quotes:
        raise ChangeError("a quote is not part of the masked texts")
    if parsed.changes != item.changes or parsed.not_understood != item.not_understood or parsed.refused != item.refused:
        raise ChangeError("changes differ after the check")
    masked = MASK in joined
    if masked != item.masked:
        raise ChangeError("masked does not match the masked texts")
    return Interpretation(
        changes=parsed.changes,
        not_understood=parsed.not_understood,
        refused=parsed.refused,
        dropped_quotes=item.dropped_quotes,
        masked=masked,
    )
