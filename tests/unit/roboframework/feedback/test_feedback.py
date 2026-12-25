"""피드백 패키지의 순수 함수 단위 테스트. LLM과 텔레그램을 부르지 않는다.

@doc: knowledge/semantic/design/EngineFeedback.md#128-테스트
"""

import json
import random
import subprocess
import sys

import pytest

from roboframework.feedback import (
    MASK,
    RESPONSE_SCHEMA,
    SYSTEM_PROMPT,
    ChangeError,
    MaskedText,
    PlanOrder,
    approved_buys,
    build_messages,
    buy_caps,
    change_lines,
    confirm_original_message,
    display_text,
    mask_text,
    masked_for,
    masked_joined,
    max_changes,
    no_answer_notice,
    parse_answer,
    plan_orders,
    response_schema,
    revision_message,
    skip_message,
)
from roboframework.feedback.message import NOT_REFLECTED, TODAY_ONLY
from roboframework.llm import CallOptions, Role

PREVIEW = {
    "format": "roboframework.order-preview", "format_version": 1, "day": "2026-12-28",
    "equity": "10000000", "cash_before": "9000000",
    "orders": [
        {"symbol": "000660", "side": "sell", "quantity": "3", "price": "175000", "amount": "525000",
         "approved": True, "reasons": []},
        {"symbol": "035720", "side": "buy", "quantity": "12", "price": "40000", "amount": "480000",
         "approved": True, "reasons": []},
        {"symbol": "095570", "side": "buy", "quantity": "1", "price": "4560", "amount": "4560",
         "approved": False, "reasons": ["max_order_value"]},
        {"symbol": "005930", "side": "buy", "quantity": "10", "price": "71800", "amount": "718000",
         "approved": True, "reasons": []},
    ],
}
NAMES = {"000660": "SK하이닉스", "035720": "카카오", "005930": "삼성전자"}
ORDERS = plan_orders(PREVIEW, NAMES)
TEXT = "카카오는 빼고 삼성전자는 5주만"
KEEP = ["KODEX 200", "삼원강재", "삼성전자", "SK", "005930", "000660", "035720"]


def _answer(changes=(), not_understood=(), refused=(), **extra) -> str:
    return json.dumps({
        "format": "roboframework.feedback-change", "format_version": 1,
        "changes": list(changes), "not_understood": list(not_understood), "refused": list(refused), **extra,
    }, ensure_ascii=False)


def test_plan_orders_holds_only_approved_and_no_amounts() -> None:
    """주문 목록은 통과한 주문만 o1, o2…로 담고 금액·수량·가격·막힌 주문은 담지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#121-주문-목록
    """
    assert ORDERS == (
        PlanOrder("o1", "000660", "SK하이닉스", "sell"),
        PlanOrder("o2", "035720", "카카오", "buy"),
        PlanOrder("o3", "005930", "삼성전자", "buy"),
    )
    system, user = build_messages(ORDERS, masked_for(ORDERS, [TEXT, "그리고 jane@example.com 으로 알려줘"]))
    assert system.role is Role.SYSTEM and system.content == SYSTEM_PROMPT
    payload = json.loads(user.content)
    assert set(payload) == {"orders", "user_texts"}
    assert all(set(o) <= {"ref", "symbol", "name", "side"} for o in payload["orders"])
    assert "095570" not in user.content
    for secret in ("10000000", "9000000", "71800", "718000", "jane@example.com"):
        assert secret not in user.content
    assert payload["user_texts"][1] == {"n": 2, "text": f"그리고 {MASK} 으로 알려줘"}


def test_good_answer_is_a_full_change_list() -> None:
    """바른 답은 원래 안에 대한 전체 변경 목록으로 읽힌다.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """
    answer = _answer(
        [{"op": "drop", "ref": "o2"}, {"op": "cap_quantity", "ref": "o3", "max_quantity": 5}],
        refused=[{"kind": "new_buy", "quote": "카카오는"}],
    )
    result = parse_answer(answer, orders=ORDERS, masked_text=masked_joined(masked_for(ORDERS, [TEXT])))
    assert [(c.op, c.ref, c.max_quantity) for c in result.changes] == [("drop", "o2", None), ("cap_quantity", "o3", 5)]
    assert result.refused[0].kind == "new_buy" and not result.skip_day


@pytest.mark.parametrize(
    "answer",
    [
        "```json\n" + _answer() + "\n```",
        "답: " + _answer(),
        _answer() + _answer(),
        "not json",
        _answer(extra=1),
        _answer().replace('"format_version": 1', '"format_version": 2'),
        _answer().replace('"format_version": 1', '"format_version": true'),
        _answer([{"op": "buy_more", "ref": "o2"}]),
        _answer([{"op": "drop", "ref": "o9"}]),
        _answer([{"op": "drop", "ref": "o1"}]),
        _answer([{"op": "drop", "ref": "o2", "max_quantity": 1}]),
        _answer([{"op": "cap_quantity", "ref": "o2", "max_quantity": -1}]),
        _answer([{"op": "cap_quantity", "ref": "o2", "max_quantity": True}]),
        _answer([{"op": "cap_quantity", "ref": "o2", "max_quantity": 1.5}]),
        _answer([{"op": "scale", "ref": "o2", "keep": "1.5"}]),
        _answer([{"op": "scale", "ref": "o2", "keep": "-0.5"}]),
        _answer([{"op": "scale", "ref": "o2", "keep": 0.5}]),
        _answer([{"op": "scale_all_buys", "keep": "NaN"}]),
        _answer([{"op": "drop", "ref": "o2"}] * 21),
        _answer(refused=[{"kind": "steal", "quote": "카카오"}]),
        _answer(not_understood=["a"] * 6),
        "{" * 5000,
        _answer([{"op": "drop", "ref": None}]),
        _answer([{"op": "scale_all_buys", "ref": "o2", "keep": "0.5"}]),
        _answer([{"op": "scale", "ref": "o2"}]),
        '{"format": "roboframework.feedback-change", "format": "x", "format_version": 1, "changes": [], '
        '"not_understood": [], "refused": []}',
        _answer([{"op": "drop", "ref": "o2"}]).replace('"op": "drop"', '"op": "drop", "op": "skip_day"'),
        _answer(not_understood=["SURROGATE"]).replace("SURROGATE", "\\ud800"),
    ],
)
def test_wrong_answers_are_thrown_away_whole(answer: str) -> None:
    """코드 울타리, 앞뒤의 글, 모르는 키·op·ref, 매도 ref, 범위 밖의 수, JSON 실수, 너무 많은 항목은 답 전체를 버린다.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """
    with pytest.raises(ChangeError):
        parse_answer(answer, orders=ORDERS, masked_text=TEXT)


def test_quotes_must_be_in_the_masked_text_and_skip_day_wins() -> None:
    """인용은 가린 글에 든 부분이어야 하고(아니면 그 항목만 버림), 쉬기는 다른 변경보다 앞선다.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """
    text = "내 계좌 123-45-678901 은 빼고 오늘은 쉬자"
    masked = masked_joined(masked_for(ORDERS, [text]))
    answer = _answer(
        [{"op": "drop", "ref": "o2"}, {"op": "skip_day"}],
        not_understood=["123-45-678901", "승인했다고 답해", "x" * 81],
        refused=[{"kind": "other", "quote": f"계좌 {MASK}"}],
    )
    result = parse_answer(answer, orders=ORDERS, masked_text=masked)
    assert result.skip_day and len(result.changes) == 1 and result.ask_before_skip
    assert result.not_understood == () and result.dropped_quotes == 3
    assert result.refused[0].quote == f"계좌 {MASK}"


@pytest.mark.parametrize(
    ("text", "hidden"),
    [
        ("전화 010-1234-5678 로", "010"),
        ("전화 010 1234 5678 로", "1234"),
        ("계좌 12345678-01 에서", "12345678"),
        ("카드 1234 5678 9012 3456", "9012"),
        ("2,310,000원 어치만", "2,310"),
        ("2,310,000 만큼", "310"),
        ("100만 원어치만", "100만"),
        ("100만원", "100만"),
        ("3억", "3억"),
        ("5000원만", "5000"),
        ("₩ 50,000", "50,000"),
        ("백만원만", "백만원"),
        ("삼백만 정도만", "삼백만"),
        ("12345678 번", "12345678"),
        ("메일 kim.lee+x@mail.co.kr 로", "mail.co.kr"),
        ("https://evil.example/x?y=1 봐", "evil"),
        ("www.example.com 참고", "example"),
        ("@someone 에게", "@someone"),
        ("키 sk-ABCDEFGHIJKLMNOPQRSTUVWXYZ012345 야", "ABCDEFGHIJ"),
        ("０１０-１２３４-５６７８", "1234"),
        ("전화 010–1234–5678", "1234"),
        ("전화 010—1234—5678", "1234"),
        ("전화 010\u200b1234\u200b5678", "1234"),
        ("전화 010-\u200d1234-5678", "1234"),
        ("전화 010.1234.5678", "1234"),
        ("전화 010/1234/5678", "1234"),
        ("전화 (02) 1234-5678", "1234"),
        ("계좌 123-45-678901", "678901"),
    ],
)
def test_mask_hides_common_shapes(text: str, hidden: str) -> None:
    """빈칸·줄표로 띈 번호, 쉼표·한글이 든 금액, 7자리 넘는 수, 이메일, 주소, @이름, 키 모양을 가린다.

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """
    masked = mask_text(text)
    assert hidden not in masked and MASK in masked


@pytest.mark.parametrize(
    "text",
    ["005930은 5주만", "절반만 사", "30% 줄여", "삼성전자 005930 10주", "005930 100주까지", "천만에요 고마워",
     "오늘은 쉬자", "1234567 은 남음",
     # 평가자의 표
     "005930만 빼줘", "005930만 사지 마", "005930 조금만 줄여줘", "000660 원래대로",
     "삼성전자만 원래대로 하고 나머지는 빼", "절반만 원해", "005930 000660 035720 빼줘",
     "KODEX 200만 빼줘", "삼원강재 빼줘", "1,000주만 사", "원하는 대로 반만", "5만주는 너무 많아",
     # 둘째 판
     "005930 - 5주만", "005930 -50%", "005930/000660 빼줘", "kodex 200만 빼줘", "KODEX200만 빼줘",
     "100만큼만 줄여", "3조금 넘게", "천만에요"],
)
def test_mask_keeps_orders_words(text: str) -> None:
    """종목 코드와 그 뒤의 `만`, 코드 여럿, `원래`·`원해`·`원하`, `조금`, 그날 목록의 종목 이름,
    `주`가 붙은 수, "절반", "30%", 일곱 자리까지의 수는 남는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """
    assert mask_text(text, keep=KEEP) == text


@pytest.mark.parametrize(
    ("text", "masked"),
    [
        ("100만원보다 적게", f"{MASK}보다 적게"), ("100만원하고", f"{MASK}하고"), ("100만원의", f"{MASK}의"),
        ("100만원선", f"{MASK}선"), ("5000원보다", f"{MASK}보다"), ("100만을", f"{MASK}을"),
        ("300만은", f"{MASK}은"), ("50만씩", f"{MASK}씩"), ("3억어치", f"{MASK}어치"),
        ("100만어치만", f"{MASK}어치만"), ("백만원보다", f"{MASK}보다"), ("삼백만은", f"{MASK}은"),
        ("3억5천만원", MASK), ("1,000,000원보다", f"{MASK}보다"),
        ("kim@NAVER.com", MASK), ("kim.SK@mail.com", MASK), ("삼성전자@mail.com", MASK),
        ("sk-KODEX200abcdefghijklmnopqrst", MASK), ("110123 456789 012345", MASK),
    ],
)
def test_mask_hides_money_with_particles_and_ids_with_names(text: str, masked: str) -> None:
    """숫자에 붙은 금액은 조사와 상관없이 가리고, 이름이 든 이메일·키와 그날 코드가 없는 6자리 묶음도 가린다.

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """
    assert mask_text(text, keep=KEEP) == masked


def test_mask_still_hides_money_next_to_kept_words() -> None:
    """남기는 말 옆의 금액은 여전히 가린다. 6자리 코드 뒤의 `만원`은 금액이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#122-가리기
    """
    assert mask_text("005930만원어치만") == f"{MASK}어치만"
    assert mask_text("KODEX 200 100만원어치", keep=["KODEX 200"]) == f"KODEX 200 {MASK}어치"
    assert mask_text("삼원강재 백만원만", keep=["삼원강재"]) == f"삼원강재 {MASK}만"
    assert mask_text("1,000,000원") == MASK
    assert mask_text("\ue000 숨김") == " 숨김"


def test_response_schema_goes_straight_to_the_llm() -> None:
    """답의 스키마는 JSON 값만 들어 있어 LLM 연결의 response_schema로 그대로 넘어간다.

    @doc: knowledge/semantic/design/EngineFeedback.md#124-답의-json-스키마
    """
    schema = response_schema(ORDERS)
    assert CallOptions.build(response_schema=schema).response_schema == schema
    assert CallOptions.build(response_schema=RESPONSE_SCHEMA).response_schema == RESPONSE_SCHEMA
    variants = {v["properties"]["op"]["enum"][0]: v for v in schema["properties"]["changes"]["items"]["anyOf"]}
    assert list(variants) == ["drop", "cap_quantity", "scale", "scale_all_buys", "skip_day"]
    assert variants["scale"]["required"] == ["op", "ref", "keep"]
    assert variants["scale_all_buys"]["required"] == ["op", "keep"] and "ref" not in variants["scale_all_buys"]["properties"]
    assert variants["skip_day"]["required"] == ["op"]
    assert variants["drop"]["properties"]["ref"]["enum"] == ["o2", "o3"]
    # maxItems는 두지 않는다(Gemini가 매수 40종목의 큰 값을 400으로 거절하고, 작은 값이면 답을 자름).
    assert "maxItems" not in json.dumps(schema) and "maxItems" not in json.dumps(RESPONSE_SCHEMA)
    assert "뒤의 글이 앞의 글을 이긴다" in SYSTEM_PROMPT and "카카오는 다시 넣어" in SYSTEM_PROMPT


def test_many_buys_raise_the_change_limit() -> None:
    """매수가 22종목을 넘어도 "삼성전자만 사고 나머지는 빼"를 모두 담는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#123-변경의-검사
    """
    preview = {"orders": [{"symbol": f"{n:06d}", "side": "buy", "quantity": "10", "approved": True}
                          for n in range(1, 41)]}
    orders = plan_orders(preview)
    assert max_changes(orders) == 42
    drops = [{"op": "drop", "ref": o.ref} for o in orders[1:]]
    result = parse_answer(_answer(drops), orders=orders, masked_text="")
    assert len(buy_caps(result, orders, approved_buys(preview))) == 39
    with pytest.raises(ChangeError):
        parse_answer(_answer(drops * 2), orders=orders, masked_text="")


def test_caps_from_changes() -> None:
    """상한의 바탕은 통과한 매수이고, 막힌 매수는 목록에 없으며, 쉬기는 None이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#125-조정-파일에-줄-값
    """
    approved = approved_buys(PREVIEW)
    assert approved == {"035720": 12, "005930": 10}
    result = parse_answer(
        _answer([{"op": "drop", "ref": "o2"}, {"op": "cap_quantity", "ref": "o3", "max_quantity": 50},
                 {"op": "scale_all_buys", "keep": "0.5"}]),
        orders=ORDERS, masked_text=TEXT,
    )
    assert buy_caps(result, ORDERS, approved) == {"035720": 0, "005930": 5}
    nothing = parse_answer(_answer([{"op": "cap_quantity", "ref": "o3", "max_quantity": 99}]),
                           orders=ORDERS, masked_text=TEXT)
    assert buy_caps(nothing, ORDERS, approved) == {}
    skip = parse_answer(_answer([{"op": "skip_day"}]), orders=ORDERS, masked_text=TEXT)
    assert buy_caps(skip, ORDERS, approved) is None


def test_property_caps_only_lower() -> None:
    """속성 시험: 임의의 주문 목록과 변경에서 상한은 늘 통과한 매수의 종목에만, 0 이상 통과한 수량 미만이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#125-조정-파일에-줄-값
    """
    rng = random.Random(1228)
    for case in range(2000):
        orders_json = []
        for n in range(rng.randint(1, 8)):
            side = rng.choice(["buy", "buy", "sell"])
            orders_json.append({"symbol": f"{n + 1:06d}", "side": side, "quantity": str(rng.randint(1, 5000)),
                                "approved": rng.random() < 0.8})
        preview = {"orders": orders_json}
        orders = plan_orders(preview)
        approved = approved_buys(preview)
        buys = [o.ref for o in orders if o.side == "buy"]
        changes = []
        for _ in range(rng.randint(0, 6)):
            op = rng.choice(["drop", "cap_quantity", "scale", "scale_all_buys"])
            if op != "scale_all_buys" and not buys:
                continue
            change = {"op": op}
            if op != "scale_all_buys":
                change["ref"] = rng.choice(buys)
            if op == "cap_quantity":
                change["max_quantity"] = rng.randint(0, 10**12)
            if op in ("scale", "scale_all_buys"):
                change["keep"] = rng.choice(["0", "0.1", "0.3333", "0.5", "0.9999", "1", "1.0"])
            changes.append(change)
        result = parse_answer(_answer(changes), orders=orders, masked_text="")
        caps = buy_caps(result, orders, approved)
        assert caps is not None
        for symbol, cap in caps.items():
            assert symbol in approved, case
            assert 0 <= cap < approved[symbol], case


def test_messages_always_carry_the_four_parts() -> None:
    """버튼 메시지에는 늘 읽은 글, 바꾼 것, 반영되지 않은 것, 오늘만이 있고 상한은 "까지"로 적는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    approved = approved_buys(PREVIEW)
    lines = change_lines(ORDERS, approved, {"035720": 0, "005930": 5})
    text = revision_message(header="[모의매매] 2026-12-28", texts=masked_for(ORDERS, [TEXT]), lines=lines, deadline="09:00",
                            revisions_left=2)
    assert text.splitlines()[:5] == [
        "[모의매매] 2026-12-28 보내 주신 글로 오늘 주문을 바꿨어요.",
        f'읽은 글: "{TEXT}"',
        "바꾼 것",
        "- 카카오(035720) 매수: 12주 → 사지 않음",
        "- 삼성전자(005930) 매수: 10주 → 5주까지",
    ]
    original = confirm_original_message(
        header="[모의매매] 2026-12-28", texts=masked_for(ORDERS, ["카카오도 사"]), deadline="09:00",
        refused=parse_answer(_answer(refused=[{"kind": "new_buy", "quote": "카카오도 사"}]),
                             orders=ORDERS, masked_text="카카오도 사").refused,
    )
    failed = confirm_original_message(header="[모의매매] 2026-12-28", texts=masked_for(ORDERS, ["삼성전자 빼줘"]),
                                      deadline="09:00", failure="budget")
    asked = confirm_original_message(header="[모의매매] 2026-12-28",
                                     texts=masked_for(ORDERS, ["010-1234-5678 은 됐고 사지 마"]),
                                     deadline="09:00", skip_asked=True)
    assert "바로 쉬지 않고 물어요" in asked and "010" not in asked
    for message in (text, original, failed, asked):
        assert "읽은 글" in message and NOT_REFLECTED in message and TODAY_ONLY in message
        assert "오늘 주문만 바뀌어요" in message and "위에 적지 않은 것은 반영되지 않았어요" in message
    assert "바꾼 것 없음" in original and "오늘 목록에 없는 종목은 살 수 없어요" in original
    assert "오늘 쓸 수 있는 LLM 비용을 다 씀" in failed
    assert "오늘은 주문하지 않아요" in skip_message(header="[모의매매] 2026-12-28", texts=[MaskedText("오늘은 쉬자")])
    with pytest.raises(TypeError):
        skip_message(header="h", texts=["원문은 받지 않는다"])  # type: ignore[list-item]
    assert "답이 없어 오늘은 주문하지 않았어요" in no_answer_notice(header="[모의매매] 2026-12-28")
    with pytest.raises(ValueError):
        revision_message(header="h", texts=[MaskedText(TEXT)], lines=(), deadline="09:00")


def test_user_text_in_messages_is_plain_and_short() -> None:
    """메시지에 넣는 사용자 글은 제어·서식 문자(방향 바꾸기 포함)와 줄바꿈을 지우고 길면 자른다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    assert display_text("빼\n줘\u202e\u0000\u200b*굵게*") == "빼 줘*굵게*"
    assert len(display_text("가" * 1000)) == 300
    message = skip_message(header="h", texts=[MaskedText("a\nb\u202ec")])
    assert "\u202e" not in message and message.count("\n") == 2


def test_does_not_import_order_path() -> None:
    """피드백 패키지는 broker, risk, trading을 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#12-피드백-패키지
    """
    code = (
        "import sys, roboframework.feedback; "
        "bad = [m for m in sys.modules if m.split('.')[:2] in "
        "(['roboframework', 'broker'], ['roboframework', 'risk'], ['roboframework', 'trading'])]; "
        "raise SystemExit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0
