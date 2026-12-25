"""LLM 답의 모양(roboframework.feedback-change 판 1), 그 검사, 답의 JSON 스키마.

@doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
"""

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from roboframework.feedback.mask import MASK

# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
CHANGE_FORMAT = "roboframework.feedback-change"
# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
CHANGE_FORMAT_VERSION = 1
# 답의 기본 최대 크기(UTF-8 바이트)와 변경 수. 그날 매수가 많으면 변경 하나에 ANSWER_BYTES_PER_CHANGE씩 늘린다.
# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
ANSWER_MAX_BYTES = 4096
# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
ANSWER_BYTES_PER_CHANGE = 96
# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
MAX_CHANGES = 20
# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
MAX_NOTES = 5
# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
QUOTE_LIMIT = 80
# 변경의 종류와 할 수 없는 것의 종류(3.1, 3.2).
# @doc: knowledge/semantic/design/EngineFeedback.md#31-변경의-모양
OPS = ("drop", "cap_quantity", "scale", "scale_all_buys", "skip_day")
# @doc: knowledge/semantic/design/EngineFeedback.md#32-늘리거나-새로-사는-요구-그-밖
REFUSED_KINDS = ("increase", "new_buy", "unblock", "keep_holding", "limit_change", "price", "other")
# 상한에 쓸 수 있는 가장 큰 수량(조정 파일의 한도와 같다).
# @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
MAX_QUANTITY = 10**12

_REF = re.compile(r"o[1-9][0-9]{0,2}")
_KEEP = re.compile(r"(0(\.[0-9]{1,4})?|1(\.0{1,4})?)")
_OP_KEYS = {
    "drop": {"op", "ref"},
    "cap_quantity": {"op", "ref", "max_quantity"},
    "scale": {"op", "ref", "keep"},
    "scale_all_buys": {"op", "keep"},
    "skip_day": {"op"},
}
_TOP_KEYS = {"format", "format_version", "changes", "not_understood", "refused"}

def max_changes(orders: Sequence["PlanOrder"]) -> int:
    """그날 변경의 최대 수: MAX_CHANGES와 (매수 수 + 2) 가운데 큰 것.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """
    return max(MAX_CHANGES, sum(1 for order in orders if order.side == "buy") + 2)


def response_schema(orders: Sequence["PlanOrder"] = ()) -> dict[str, Any]:
    """답의 JSON 스키마. create_llm으로 만든 LLM의 complete(response_schema=...)에 그대로 넘긴다.

    변경마다 op에 맞는 칸을 anyOf로 정한다(scale_all_buys에는 ref가 없고, scale에는 keep이 있어야 한다).
    맞는지는 parse_answer가 다시 본다.

    @doc: knowledge/semantic/design/EngineFeedback.md#124-답의-json-스키마
    """
    buy_refs = [o.ref for o in orders if o.side == "buy"]
    ref: dict[str, Any] = {"type": "string", "enum": buy_refs} if buy_refs else {"type": "string"}
    keep = {"type": "string", "description": "남기는 몫, 0~1. 30% 줄이기는 \"0.7\", 30%만 사기는 \"0.3\""}

    def variant(op: str, **fields: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"op": {"type": "string", "enum": [op]}, **fields},
            "required": ["op", *fields],
        }

    return {
        "type": "object",
        "properties": {
            "format": {"type": "string", "enum": [CHANGE_FORMAT]},
            "format_version": {"type": "integer", "enum": [CHANGE_FORMAT_VERSION]},
            "changes": {
                "type": "array",
                "maxItems": max_changes(orders),
                "items": {
                    "anyOf": [
                        variant("drop", ref=ref),
                        variant("cap_quantity", ref=ref, max_quantity={"type": "integer", "minimum": 0}),
                        variant("scale", ref=ref, keep=keep),
                        variant("scale_all_buys", keep=keep),
                        variant("skip_day"),
                    ]
                },
            },
            "not_understood": {"type": "array", "maxItems": MAX_NOTES, "items": {"type": "string"}},
            "refused": {
                "type": "array",
                "maxItems": MAX_NOTES,
                "items": {
                    "type": "object",
                    "properties": {
                        "kind": {"type": "string", "enum": list(REFUSED_KINDS)},
                        "quote": {"type": "string"},
                    },
                    "required": ["kind", "quote"],
                },
            },
        },
        "required": ["format", "format_version", "changes", "not_understood", "refused"],
    }


# 주문 목록 없이 만든 스키마(ref를 목록으로 묶지 않음). 보통은 response_schema(orders)를 쓴다.
# @doc: knowledge/semantic/design/EngineFeedback.md#124-답의-json-스키마
RESPONSE_SCHEMA: dict[str, Any] = response_schema()


class ChangeError(ValueError):
    """LLM의 답이 정해진 모양이 아니다. 답 전체를 버린다.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """


@dataclass(frozen=True)
class PlanOrder:
    """LLM에 보이는 주문 하나: 짧은 이름, 종목 코드, 이름(모르면 None), 매수·매도.

    @doc: knowledge/semantic/design/EngineFeedback.md#121-주문-목록
    """

    ref: str
    symbol: str
    name: str | None
    side: str


@dataclass(frozen=True)
class Change:
    """검사를 지난 변경 하나. 쓰지 않는 칸은 None이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """

    op: str
    ref: str | None = None
    max_quantity: int | None = None
    keep: Decimal | None = None


@dataclass(frozen=True)
class Refusal:
    """할 수 없는 요구 하나: 종류와 가린 사용자 글의 인용.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """

    kind: str
    quote: str


@dataclass(frozen=True)
class Interpretation:
    """검사를 지난 해석: 원래 안에 대한 전체 변경 목록, 이해하지 못한 것, 할 수 없는 것,
    인용이 글에 없어 버린 항목의 수.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """

    changes: tuple[Change, ...]
    not_understood: tuple[str, ...]
    refused: tuple[Refusal, ...]
    dropped_quotes: int = 0
    masked: bool = False

    @property
    def skip_day(self) -> bool:
        """오늘 쉬기인지."""
        return any(change.op == "skip_day" for change in self.changes)

    @property
    def ask_before_skip(self) -> bool:
        """가려진 부분이 있는 글에서 나온 쉬기인지. 그러면 바로 쉬지 않고 원래 안 확인으로 묻는다."""
        return self.skip_day and self.masked


def plan_orders(preview: Mapping[str, Any], names: Mapping[str, str] | None = None) -> tuple[PlanOrder, ...]:
    """원래 미리 보기에서 위험 관리를 통과한 주문만 차례대로 o1, o2, …로 이름 붙인다.

    금액·수량·가격은 담지 않는다(LLM에 보내지 않는다).

    @doc: knowledge/semantic/design/EngineFeedback.md#121-주문-목록
    """
    orders = preview.get("orders") if isinstance(preview, Mapping) else None
    if not isinstance(orders, list):
        raise ChangeError("preview orders must be a list")
    names = names or {}
    plan = []
    for order in orders:
        if not isinstance(order, Mapping) or order.get("approved") is not True:
            continue
        symbol, side = order.get("symbol"), order.get("side")
        if not isinstance(symbol, str) or side not in ("buy", "sell"):
            raise ChangeError("preview order must have a symbol and a side")
        plan.append(PlanOrder(ref=f"o{len(plan) + 1}", symbol=symbol, name=names.get(symbol), side=side))
    if len(plan) > 999:
        raise ChangeError("too many orders")
    return tuple(plan)


def parse_answer(text: str, *, orders: Sequence[PlanOrder], masked_text: str) -> Interpretation:
    """LLM 답의 글을 검사한다. 모양이 틀리면 ChangeError로 답 전체를 버린다.

    JSON 하나여야 한다. 앞뒤의 빈칸만 떼고, 코드 울타리(```)나 앞뒤의 글은 떼지 않고 틀린 답으로 본다.
    인용(not_understood, refused의 quote)은 가린 글(masked_text)에 그대로 든 부분이어야 하고,
    아니면 그 항목만 버리고 dropped_quotes를 센다.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """
    if not isinstance(text, str):
        raise ChangeError("answer must be text")
    limit = max_changes(orders)
    max_bytes = ANSWER_MAX_BYTES + ANSWER_BYTES_PER_CHANGE * max(0, limit - MAX_CHANGES)
    try:
        size = len(text.encode("utf-8"))
    except UnicodeEncodeError:
        raise ChangeError("answer has an unpaired surrogate") from None
    if size > max_bytes:
        raise ChangeError(f"answer is larger than {max_bytes} bytes")
    try:
        data = json.loads(
            text.strip(), parse_float=_no_float, parse_constant=_no_float, object_pairs_hook=_unique_keys
        )
    except ChangeError:
        raise
    except (ValueError, RecursionError):
        raise ChangeError("answer is not one JSON value (code fences are not accepted)") from None
    _require_text(data)
    if not isinstance(data, dict) or set(data) != _TOP_KEYS:
        raise ChangeError(f"answer keys must be {sorted(_TOP_KEYS)}")
    if data["format"] != CHANGE_FORMAT or type(data["format_version"]) is not int:
        raise ChangeError("answer format is wrong")
    if data["format_version"] != CHANGE_FORMAT_VERSION:
        raise ChangeError("answer format_version is wrong")
    by_ref = {order.ref: order for order in orders}
    changes = _changes(data["changes"], by_ref, limit)
    notes = data["not_understood"]
    refused = data["refused"]
    if not isinstance(notes, list) or len(notes) > MAX_NOTES or not all(isinstance(n, str) for n in notes):
        raise ChangeError(f"not_understood must be a list of up to {MAX_NOTES} texts")
    if not isinstance(refused, list) or len(refused) > MAX_NOTES:
        raise ChangeError(f"refused must be a list of up to {MAX_NOTES} items")
    kept_notes, kept_refused, dropped = [], [], 0
    for note in notes:
        if _quoted(note, masked_text):
            kept_notes.append(note)
        else:
            dropped += 1
    for item in refused:
        if not isinstance(item, dict) or set(item) != {"kind", "quote"}:
            raise ChangeError("each refused item must have exactly kind and quote")
        if item["kind"] not in REFUSED_KINDS or not isinstance(item["quote"], str):
            raise ChangeError("refused kind or quote is wrong")
        if _quoted(item["quote"], masked_text):
            kept_refused.append(Refusal(kind=item["kind"], quote=item["quote"]))
        else:
            dropped += 1
    if any(change.op == "skip_day" for change in changes):
        # 가장 줄이는 쪽만 쓴다.
        changes = (Change(op="skip_day"),)
    return Interpretation(
        changes=changes,
        not_understood=tuple(kept_notes),
        refused=tuple(kept_refused),
        dropped_quotes=dropped,
        masked=MASK in masked_text,
    )


def _changes(items: object, by_ref: Mapping[str, PlanOrder], limit: int) -> tuple[Change, ...]:
    if not isinstance(items, list) or len(items) > limit:
        raise ChangeError(f"changes must be a list of up to {limit} items")
    changes = []
    for item in items:
        if not isinstance(item, dict) or item.get("op") not in OPS:
            raise ChangeError("each change must have a known op")
        op = item["op"]
        if set(item) != _OP_KEYS[op]:
            raise ChangeError(f"{op} must have exactly {sorted(_OP_KEYS[op])}")
        ref = item.get("ref")
        if "ref" in item:
            if not isinstance(ref, str) or not _REF.fullmatch(ref) or ref not in by_ref:
                raise ChangeError("ref is not in the order list")
            if by_ref[ref].side != "buy":
                raise ChangeError("changes may only point to buys")
        quantity = item.get("max_quantity")
        if op == "cap_quantity" and (type(quantity) is not int or not 0 <= quantity <= MAX_QUANTITY):
            raise ChangeError(f"max_quantity must be an int from 0 to {MAX_QUANTITY}")
        keep = None
        if "keep" in item:
            keep = _keep(item["keep"])
        changes.append(Change(op=op, ref=ref, max_quantity=quantity, keep=keep))
    return tuple(changes)


def _keep(value: object) -> Decimal:
    if not isinstance(value, str) or not _KEEP.fullmatch(value):
        raise ChangeError("keep must be a number from 0 to 1 written as text")
    try:
        return Decimal(value)
    except InvalidOperation:
        raise ChangeError("keep must be a number from 0 to 1 written as text") from None


def _quoted(quote: object, masked_text: str) -> bool:
    return isinstance(quote, str) and 0 < len(quote.strip()) and len(quote) <= QUOTE_LIMIT and quote in masked_text


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ChangeError("answer repeats a key")
    return dict(pairs)


def _require_text(value: object) -> None:
    # 짝 없는 서로게이트("\ud800")는 JSON으로는 읽히지만 UTF-8 글이 아니다.
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                raise ChangeError("answer has an unpaired surrogate") from None
        elif isinstance(item, dict):
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)


def _no_float(text: str) -> object:
    raise ChangeError(f"numbers must be int or text, got {text}")
