"""사용자에게 보이는 글: 바뀐 안, 원래 안 확인, 오늘 쉬기, 답이 없던 날의 알림.

모든 글은 코드가 만든다. LLM이 쓴 글은 가린 사용자 글의 인용뿐이다. 글은 꾸밈 없는 보통 글이고,
봇이 send_text로 보낼 때 텔레그램의 꾸밈 기호를 이스케이프한다.

@doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
"""

import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from roboframework.feedback.change import PlanOrder, Refusal
from roboframework.feedback.mask import MaskedText

# 버튼이 달린 메시지에 늘 넣는 두 줄.
# @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
NOT_REFLECTED = "위에 적지 않은 것은 반영되지 않았어요."
# @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
TODAY_ONLY = "오늘 주문만 바뀌어요. 내일은 다시 원래 방법으로 정해요."
# 할 수 없는 것의 종류마다의 글.
# @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
REFUSED_TEXT = {
    "increase": "주문을 늘리는 것은 글로 바꿀 수 없어요. 줄이거나 빼는 것만 돼요.",
    "new_buy": "오늘 목록에 없는 종목은 살 수 없어요.",
    "unblock": "위험 관리가 막은 주문은 풀 수 없어요.",
    "keep_holding": "파는 주문은 글로 바꿀 수 없어요.",
    "limit_change": "한도와 자동 투자는 글로 바꿀 수 없어요. 앱이나 /auto로 바꿔요.",
    "price": "가격은 정할 수 없어요. 주문은 시장가예요.",
    "other": "이 요구는 글로 바꿀 수 없어요.",
}
# 읽지 못한 까닭마다 원래 안 확인(예 5)의 첫 줄에서 머리말 뒤에 오는 글. 해석 결과의 실패 종류(FAILURE_KINDS)와
# 매매 서비스의 까닭(no_service, dry_run_failed, recheck_failed, revision_limit, not_read)을 모두 담는다.
# @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
FAILURE_TEXT = {
    "budget": "글을 읽지 못했어요(오늘 쓸 수 있는 LLM 비용을 다 씀).",
    "ledger": "글을 읽지 못했어요(LLM 비용 기록을 읽지 못함).",
    "network": "글을 읽지 못했어요(LLM에 닿지 못함).",
    "timeout": "글을 읽지 못했어요(시간이 모자람).",
    "blocked": "글을 읽지 못했어요(LLM이 답하지 않음).",
    "bad_request": "글을 읽지 못했어요(LLM이 요청을 받지 않음).",
    "malformed": "글을 읽지 못했어요(답의 모양이 틀림).",
    "call_limit": "오늘 글을 읽는 수를 다 써서 읽지 못했어요. 오늘은 글로 더 바꿀 수 없어요.",
    "too_long": "보낸 글을 모두 합치면 너무 길어(1,000자 넘음) 읽지 못했어요. 오늘은 글로 더 바꿀 수 없어요.",
    "too_many": "오늘 보낸 글이 너무 많아 읽지 못했어요. 오늘은 글로 더 바꿀 수 없어요.",
    "context": "글을 읽지 못했어요(오늘 주문 목록을 읽지 못함).",
    "interrupted": "글을 읽지 못했어요(피드백 서비스가 읽는 중에 멈춤).",
    "error": "글을 읽지 못했어요(알 수 없는 까닭).",
    "no_service": "글을 읽지 못했어요(피드백 서비스가 응답하지 않음).",
    "dry_run_failed": "글을 읽지 못했어요(바꾼 안을 확인하지 못함).",
    "recheck_failed": "글을 읽지 못했어요(해석을 다시 확인하지 못함).",
    "revision_limit": "오늘 보낼 수 있는 바뀐 안을 다 보냈어요. 오늘은 글로 더 바꿀 수 없어요.",
    "not_read": "보낸 글을 읽지 않았어요(바꿀 수 있는 시각이 지났거나, 글이 길었거나, 오늘 더 바꿀 수 없거나, "
                "오늘 주문의 상태를 읽지 못함).",
}
# 메시지에 넣는 사용자 글 하나의 최대 길이.
# @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
SHOWN_TEXT_LIMIT = 300


@dataclass(frozen=True)
class ChangeLine:
    """바뀐 매수 하나: 종목 코드, 이름(모르면 None), 원래 수량, 상한.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """

    symbol: str
    name: str | None
    before: int
    after: int


def change_lines(
    orders: Sequence[PlanOrder], approved: Mapping[str, int], caps: Mapping[str, int]
) -> tuple[ChangeLine, ...]:
    """줄어든 매수마다 한 줄을 주문 목록의 차례로 만든다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    lines = []
    for order in orders:
        if order.side == "buy" and order.symbol in caps:
            lines.append(ChangeLine(order.symbol, order.name, approved[order.symbol], caps[order.symbol]))
    return tuple(lines)


def display_text(text: str, limit: int = SHOWN_TEXT_LIMIT) -> str:
    """메시지에 넣을 사용자 글: 제어·서식 문자(방향 바꾸기 포함)를 지우고 줄바꿈을 빈칸으로, 길면 자른다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    cleaned = "".join(
        " " if ch in "\n\r\t" else ch for ch in text if ch in "\n\r\t" or not unicodedata.category(ch).startswith("C")
    )
    cleaned = " ".join(cleaned.split())
    if len(cleaned) > limit:
        cleaned = cleaned[: limit - 1] + "…"
    return cleaned


def revision_message(
    *,
    header: str,
    texts: Sequence[MaskedText],
    lines: Sequence[ChangeLine],
    not_understood: Sequence[str] = (),
    refused: Sequence[Refusal] = (),
    dropped_quotes: int = 0,
    deadline: str,
    revisions_left: int | None = None,
) -> str:
    """바뀐 안의 버튼 메시지(예 1·2). 바꾼 뒤의 주문 목록과 요약은 부르는 쪽이 뒤에 붙인다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    if not lines:
        raise ValueError("a revision needs at least one changed buy")
    out = [f"{header} 보내 주신 글로 오늘 주문을 바꿨어요.", *_read(texts), "바꾼 것"]
    out += [f"- {_label(line.symbol, line.name)} 매수: {line.before}주 → {_after(line.after)}" for line in lines]
    out += _notes(not_understood, refused, dropped_quotes)
    out += [NOT_REFLECTED, TODAY_ONLY,
            f"승인하면 바꾼 대로 주문해요. 거절하거나 {deadline}까지 답이 없으면 오늘은 주문하지 않아요."]
    if revisions_left is not None:
        out.append(f"다르게 바꾸려면 다시 글로 적어 주세요(오늘 {revisions_left}번 남음).")
    return "\n".join(out)


def confirm_original_message(
    *,
    header: str,
    texts: Sequence[MaskedText],
    deadline: str,
    failure: str | None = None,
    skip_asked: bool = False,
    not_understood: Sequence[str] = (),
    refused: Sequence[Refusal] = (),
    dropped_quotes: int = 0,
) -> str:
    """원래 안 확인의 버튼 메시지. failure가 없으면 바꾼 것이 없을 때(예 3), 있으면 읽지 못했을 때(예 5).
    skip_asked면 가려진 부분이 있는 글을 쉬자는 뜻으로 읽어 바로 쉬지 않고 묻는 것이다(3.4).

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    if skip_asked:
        out = [f"{header} 오늘은 쉬자는 뜻으로 읽었지만, 가린 부분이 있어 바로 쉬지 않고 물어요.", *_read(texts)]
        out.append("쉬려면 거절을 누르거나 답하지 않으면 돼요.")
    elif failure is None:
        out = [f"{header} 보내 주신 글로 바꾼 것이 없어요.", *_read(texts)]
        out += _notes(not_understood, refused, dropped_quotes)
    else:
        if failure not in FAILURE_TEXT:
            raise ValueError(f"unknown failure {failure!r}")
        # not_read는 받은 글이 없을 수 있다(2.6의 차례 2·7·8·9).
        out = [f"{header} {FAILURE_TEXT[failure]}", *(_read(texts) if texts or failure != "not_read" else [])]
    out += ["바꾼 것 없음. 보낸 글은 반영되지 않았어요.", NOT_REFLECTED, TODAY_ONLY,
            f"원래대로 주문할까요? 승인하면 원래 안대로 주문해요. 거절하거나 {deadline}까지 답이 없으면 "
            "오늘은 주문하지 않아요."]
    return "\n".join(out)


def bot_confirm_message(*, header: str, deadline: str, revised: bool = False) -> str:
    """봇이 보내는 다시 확인 `-k<n>`(2.6). 받은 글을 처리하는 동안 누른 승인을 다시 묻는다.
    revised면 바뀐 안 `-r<n>`의 승인을 다시 묻는 것이고, 승인하면 그 바뀐 안대로 주문한다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    plan = "앞의 바뀐 안대로" if revised else "원래대로"
    return "\n".join([
        f"{header} 보낸 글은 아직 반영되지 않았어요. {plan} 주문할까요?",
        f"승인하면 {plan} 주문해요. 거절하거나 {deadline}까지 답이 없으면 오늘은 주문하지 않아요.",
        "글을 반영한 안을 기다리려면 답하지 않아도 돼요. 새 안이 오면 이 확인을 대신해요.",
    ])


def too_late_notice(*, header: str, list_day: bool, has_button: bool, answered: str | None = None) -> str:
    """REVISION_SEND_LIMIT가 지나 반영하지 못한 글이 있을 때 한 번 보내는 알림(7절). 버튼이 없는 알림이다.
    has_button은 글 뒤에 넣은 버튼 메시지가 있는지, answered는 그때 유효한 요청에 이미 온 답(`approved`,
    `rejected`, 없으면 None)이다. 답이 있으면 has_button과 list_day를 보지 않고 그 답에 맞는 글이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    if answered == "approved":
        tail = "이미 승인한 안으로 주문해요. 막으려면 /halt."
        return f"{header} 시간이 모자라 마지막에 보낸 글을 반영하지 못했어요. {tail}"
    if answered == "rejected":
        tail = "이미 거절했으므로 오늘은 주문하지 않아요."
        return f"{header} 시간이 모자라 마지막에 보낸 글을 반영하지 못했어요. {tail}"
    if answered is not None:
        raise ValueError("answered must be approved, rejected or None")
    if has_button:
        tail = "오늘은 앞에 보낸 버튼으로 고른 안만 주문해요. 버튼을 누르지 않으면 오늘은 주문하지 않아요."
        return f"{header} 시간이 모자라 마지막에 보낸 글을 반영하지 못했어요. {tail}"
    if list_day:
        tail = "오늘은 버튼으로 고른 안만 주문하는데, 고를 버튼이 없어 주문하지 않아요."
    else:
        tail = "오늘은 버튼으로 고른 안만 주문해요. 원래 요청의 버튼으로 답할 수 있어요."
    return f"{header} 시간이 모자라 글을 반영하지 못했어요. {tail}"


def skip_message(*, header: str, texts: Sequence[MaskedText]) -> str:
    """오늘 쉬기의 알림(예 4, 버튼 없음).

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    return "\n".join([
        f"{header} 오늘은 쉬자는 뜻으로 이해했어요. 오늘은 주문하지 않아요.",
        *_read(texts),
        "내일은 평소대로 정해요. 내일부터 계속 멈추려면 /auto off(다시 켤 때까지 이어져요).",
    ])


def no_answer_notice(*, header: str) -> str:
    """글을 보낸 날 답이 없어 주문하지 않았다는 알림(예 6).

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    return f"{header} 글을 보낸 날이라 버튼으로 고른 안만 주문하는데, 답이 없어 오늘은 주문하지 않았어요."


def _read(texts: Sequence[MaskedText]) -> list[str]:
    # 원문이 메시지로 가지 않게 가린 글(MaskedText)만 받는다.
    if not texts:
        raise ValueError("texts must not be empty")
    if not all(isinstance(text, MaskedText) for text in texts):
        raise TypeError("texts must be MaskedText (masked text only)")
    if len(texts) == 1:
        return [f'읽은 글: "{display_text(texts[0].text)}"']
    return [f'읽은 글 {n}: "{display_text(text.text)}"' for n, text in enumerate(texts, start=1)]


def _notes(not_understood: Sequence[str], refused: Sequence[Refusal], dropped: int) -> list[str]:
    out = []
    if not_understood or dropped:
        out.append("이해하지 못한 것 (바꾸지 않았어요)")
        out += [f'- "{display_text(note)}"' for note in not_understood]
        if dropped:
            out.append("- 일부를 이해하지 못했어요")
    if refused:
        out.append("할 수 없는 것")
        out += [f'- "{display_text(r.quote)}": {REFUSED_TEXT[r.kind]}' for r in refused]
    return out


def _label(symbol: str, name: str | None) -> str:
    return f"{display_text(name, 40)}({symbol})" if name else symbol


def _after(quantity: int) -> str:
    return "사지 않음" if quantity == 0 else f"{quantity}주까지"
