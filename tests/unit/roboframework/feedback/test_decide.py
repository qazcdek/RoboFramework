"""봇과 매매 서비스의 피드백 판단(2.4~2.6, 7절)과 표시 파일의 단위·속성 시험.

@doc: knowledge/semantic/design/EngineFeedback.md#146-테스트
"""

import datetime as dt
import json
import random
import subprocess
import sys
from pathlib import Path

import pytest

from roboframework.feedback import (
    bot_confirm_message,
    masked_for,
    masked_joined,
    parse_answer,
    plan_orders,
    too_late_notice,
)
from roboframework.feedback.decide import (
    BUTTON_UNREADABLE_REPLY,
    Answer,
    BotTextState,
    ButtonAction,
    CheckedResult,
    DayKind,
    DayState,
    DryRunOutcome,
    FeedbackSchedule,
    FeedbackTick,
    NextAction,
    Plan,
    RequestKind,
    RequestState,
    ResultCheck,
    after_dry_run,
    check_result,
    decide_button,
    decide_order,
    decide_text,
    next_action,
    next_request_id,
    reask_fields,
    recover_sent,
    request_day,
    request_kind,
    texts_processing,
    valid_request,
)
from roboframework.feedback.files import (
    ClosedMark,
    DoneMark,
    FeedbackContext,
    FeedbackFileError,
    FeedbackPaths,
    HeldMark,
    InboxText,
    Interpreted,
    SentMark,
    context_sha256,
    scan_sent,
    read_calls_used,
    read_closed,
    read_done,
    read_held,
    read_sent,
    sent_file,
    write_closed,
    write_done,
    write_held,
    write_sent,
)

KST = dt.timezone(dt.timedelta(hours=9))
DAY = "2026-12-28"
OPEN = dt.datetime(2026, 12, 28, 9, 0, tzinfo=KST)
SCHEDULE = FeedbackSchedule(OPEN)
T0 = dt.datetime(2026, 12, 28, 8, 10, tzinfo=KST)
TRADE = f"trade-{DAY}"
LIST = f"list-{DAY}"
SHA = "a" * 64


def _req(request_id: str, sent_min: int | None = None, answer: Answer | None = None, *,
         sent: str | None = None, adjust_sha256: str | None = None, reasks: str | None = None,
         reask_plan: str | None = None) -> RequestState:
    sent_at = None if sent_min is None else T0 + dt.timedelta(minutes=sent_min)
    return RequestState(request_id, sent="sent" if sent_at else sent, sent_at=sent_at, answer=answer,
                        adjust_sha256=adjust_sha256, reasks=reasks, reask_plan=reask_plan)


def test_schedule_normal_and_late_open_day() -> None:
    """2.1의 시각이 개장 시각에서 나오고, 늦게 여는 날(2027-01-04 10:00)도 맞다.

    @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
    """
    assert (SCHEDULE.cutoff_at.time(), SCHEDULE.revision_send_limit.time(), SCHEDULE.no_service_at.time(),
            SCHEDULE.expires_at.time(), SCHEDULE.order_at.time()) == (
        dt.time(8, 45), dt.time(8, 55), dt.time(8, 53), dt.time(9, 0), dt.time(9, 1))
    late = FeedbackSchedule(dt.datetime(2027, 1, 4, 10, 0, tzinfo=KST))
    assert (late.cutoff_at.time(), late.revision_send_limit.time(), late.no_service_at.time(),
            late.expires_at.time(), late.order_at.time()) == (
        dt.time(9, 45), dt.time(9, 55), dt.time(9, 53), dt.time(10, 0), dt.time(10, 1))
    base = dict(registered=True, morning_sent=True, day_kind=DayKind.LIST, cutoff_at=late.cutoff_at, text_length=5)
    assert decide_text(BotTextState(now=dt.datetime(2027, 1, 4, 9, 40, tzinfo=KST), **base)).accept
    assert decide_text(BotTextState(now=dt.datetime(2027, 1, 4, 9, 50, tzinfo=KST), **base)).row == 7
    nine = dt.datetime(2027, 1, 4, 9, 0, tzinfo=KST)
    assert after_dry_run(exit_code=0, timed_out=False, preview_ok=True, now=nine,
                         schedule=late, new_text=False) is DryRunOutcome.QUEUE_REVISION
    assert after_dry_run(exit_code=0, timed_out=False, preview_ok=True, now=late.revision_send_limit,
                         schedule=late, new_text=False) is DryRunOutcome.TOO_LATE
    tick = FeedbackTick(now=nine, schedule=late, held=True, inbox_ids=frozenset({1}))
    assert next_action(tick).action is NextAction.WAIT  # 보통 날이면 no_service 뒤지만 늦게 여는 날은 아직
    with pytest.raises(ValueError):
        FeedbackSchedule(dt.datetime(2027, 1, 4, 10, 0))


def test_request_kind_and_valid_request() -> None:
    """요청 이름의 종류와 유효한 요청(2.4): 가장 늦게 보낸 버튼 메시지, 없으면 아침 요청, 모호하면 None.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    assert [request_kind(x) for x in (TRADE, LIST, f"{TRADE}-r1", f"{TRADE}-c2", f"{TRADE}-k1")] == [
        RequestKind.TRADE, RequestKind.LIST, RequestKind.REVISION, RequestKind.CONFIRM_ORIGINAL,
        RequestKind.BOT_CONFIRM]
    for bad in ("trade-2026-13-01", "x-2026-12-28", f"{TRADE}-r0", f"{TRADE}/x", "../trade"):
        with pytest.raises(ValueError):
            request_kind(bad)
    base = _req(TRADE)
    r1, k1 = _req(f"{TRADE}-r1", 5), _req(f"{TRADE}-k1", 9)
    assert valid_request((base,), TRADE) is base
    assert valid_request((base, _req(f"{TRADE}-r2"), _req(f"{TRADE}-c1", sent="not_sent")), TRADE) is base
    assert valid_request((base, r1), TRADE) is r1
    assert valid_request((base, r1, k1), TRADE) is k1
    assert valid_request((base, r1, _req(f"{TRADE}-c1", 5)), TRADE) is None
    assert valid_request((r1,), TRADE) is None
    assert valid_request((base, base), TRADE) is None
    assert valid_request((base, _req(LIST)), TRADE) is None
    # 날짜가 다른 요청이 섞여 있으면 확실하지 않다.
    other_day = _req("trade-2026-12-29-r1", 7)
    assert valid_request((base, other_day), TRADE) is None
    assert valid_request((base, _req("trade-2026-12-27-k1")), TRADE) is None


def test_next_request_id_never_reuses_a_number() -> None:
    """새 버튼 메시지의 번호는 상태 파일과 sent/에 있는 같은 글자의 가장 큰 번호 + 1이다(보내지 못한 번호도).

    @doc: knowledge/semantic/design/EngineFeedback.md#147-서비스가-부르는-차례
    """
    assert next_request_id(TRADE, "r", ()) == f"{TRADE}-r1"
    assert next_request_id(TRADE, "r", (f"{TRADE}-r1", f"{TRADE}-r3", f"{TRADE}-c5", f"{TRADE}-k2")) == f"{TRADE}-r4"
    assert next_request_id(LIST, "k", (f"{LIST}-k1",)) == f"{LIST}-k2"
    for args in ((f"{TRADE}-r1", "r", ()), (TRADE, "x", ()), (TRADE, "c", (f"{TRADE}-c999",))):
        with pytest.raises(ValueError):
            next_request_id(*args)


@pytest.mark.parametrize(
    ("state", "plan", "reason", "counted"),
    [
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE, answer=Answer.APPROVED),), unreadable=True),
         Plan.NONE, "unreadable", False),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE, answer=Answer.APPROVED), _req(f"{TRADE}-r1", 3)), held=True),
         Plan.NONE, "stray_answer", False),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE),), held=True, skipped=True), Plan.NONE, "skipped", False),
        (DayState(DAY, DayKind.APPROVAL,
                  (_req(TRADE), _req(f"{TRADE}-r1", 3, Answer.APPROVED, adjust_sha256=SHA)), held=True),
         Plan.REVISED, "approved_revision", True),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE), _req(f"{TRADE}-c1", 3, Answer.APPROVED)), held=True),
         Plan.ORIGINAL, "approved_original", True),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-c1", 2),
                                      _req(f"{LIST}-k1", 3, Answer.APPROVED, reasks=f"{LIST}-c1",
                                           reask_plan="original")), held=True),
         Plan.ORIGINAL, "approved_original", None),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE), _req(f"{TRADE}-k1", 3, Answer.APPROVED, reasks=TRADE,
                                                              reask_plan="original")), held=True),
         Plan.ORIGINAL, "approved_original", True),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE, answer=Answer.APPROVED),)),
         Plan.ORIGINAL, "approved_original", True),
        (DayState(DAY, DayKind.APPROVAL,
                  (_req(TRADE), _req(f"{TRADE}-r1", 3, Answer.REJECTED, adjust_sha256=SHA)), held=True),
         Plan.NONE, "rejected", False),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-r1", 3, adjust_sha256=SHA)), held=True),
         Plan.NONE, "held_no_answer", None),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE),)), Plan.NONE, "no_answer", False),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0),)), Plan.ORIGINAL, "list_as_is", None),
        (DayState(DAY, DayKind.LIST, (_req(LIST),)), Plan.ORIGINAL, "list_not_sent", None),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE), _req(f"{TRADE}-r1", 3, Answer.APPROVED)), held=True),
         Plan.NONE, "uncertain_requests", False),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0, Answer.APPROVED),)), Plan.NONE, "stray_answer", None),
        (DayState(DAY, DayKind.APPROVAL, (_req(f"{TRADE}-r1", 3, Answer.APPROVED, adjust_sha256=SHA),)),
         Plan.NONE, "uncertain_requests", False),
        # -r을 다시 묻는 -k는 그 조정 해시를 갖고, 그 승인은 바뀐 안의 승인이다.
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-r1", 3, adjust_sha256=SHA),
                                      _req(f"{LIST}-k1", 5, Answer.APPROVED, adjust_sha256=SHA, reasks=f"{LIST}-r1",
                                           reask_plan="revised")), held=True),
         Plan.REVISED, "approved_revision", None),
        # 앞 판의 재현: -r을 다시 묻는 -k에 조정 해시가 빠지면 원래 안으로 사지 않고 주문하지 않는다.
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-r1", 3, adjust_sha256=SHA),
                                      _req(f"{LIST}-k1", 5, Answer.APPROVED)), held=True),
         Plan.NONE, "uncertain_requests", None),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-r1", 3, adjust_sha256=SHA),
                                      _req(f"{LIST}-k1", 5, Answer.APPROVED, reasks=f"{LIST}-r1",
                                           reask_plan="revised")), held=True),
         Plan.NONE, "uncertain_requests", None),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-r1", 3, adjust_sha256=SHA),
                                      _req(f"{LIST}-k1", 5, Answer.APPROVED, reasks=f"{LIST}-r1",
                                           reask_plan="original")), held=True),
         Plan.NONE, "uncertain_requests", None),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-r1", 3, adjust_sha256=SHA),
                                      _req(f"{LIST}-k1", 5, Answer.APPROVED, adjust_sha256="b" * 64,
                                           reasks=f"{LIST}-r1", reask_plan="revised")), held=True),
         Plan.NONE, "uncertain_requests", None),
        (DayState(DAY, DayKind.LIST, (_req(LIST, 0), _req(f"{LIST}-k1", 5, Answer.APPROVED, adjust_sha256=SHA,
                                                           reasks=f"{LIST}-r2", reask_plan="revised")),
                  held=True), Plan.NONE, "uncertain_requests", None),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE), _req(f"{TRADE}-k1", 3, Answer.APPROVED, reasks=TRADE)),
                  held=True), Plan.NONE, "uncertain_requests", False),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE), _req(f"{TRADE}-c1", 3, Answer.APPROVED, adjust_sha256=SHA)),
                  held=True), Plan.NONE, "uncertain_requests", False),
        (DayState(DAY, DayKind.APPROVAL, (_req(TRADE), _req("trade-2026-12-27-r1", 3, Answer.APPROVED,
                                                              adjust_sha256=SHA)), held=True),
         Plan.NONE, "uncertain_requests", False),
    ],
)
def test_order_table_rows(state: DayState, plan: Plan, reason: str, counted) -> None:
    """2.5의 표의 줄마다: 주문할 안, 까닭, 승인한 날로 세는지.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    decision = decide_order(state)
    assert (decision.plan, decision.reason, decision.counts_as_approved) == (plan, reason, counted)
    if plan is Plan.REVISED:
        assert decision.adjust_sha256 == SHA and decision.request_id in (f"{TRADE}-r1", f"{LIST}-k1")


def _random_state(rng: random.Random) -> DayState:
    kind = rng.choice(list(DayKind))
    base_id = TRADE if kind is DayKind.APPROVAL else LIST
    answers = [None, None, Answer.APPROVED, Answer.REJECTED]
    sent_base = rng.random() < 0.7
    requests = [RequestState(base_id, sent="sent" if sent_base else None, sent_at=T0 if sent_base else None,
                             answer=rng.choice(answers) if rng.random() < 0.4 else None)]
    for n in range(rng.randrange(0, 5)):
        letter = rng.choice("rck")
        status = rng.choice(["sent", "sent", "not_sent", None])
        sent_at = T0 + dt.timedelta(minutes=rng.randrange(1, 6)) if status == "sent" else None
        sha = rng.choice([SHA, SHA, "b" * 64, None])
        reasks = reask_plan = None
        if letter == "k" and rng.random() < 0.8:
            reasks = rng.choice([base_id] + [f"{base_id}-{x}{m}" for x in "rc" for m in range(1, 5)])
            reask_plan = rng.choice(["original", "revised", None])
        requests.append(RequestState(f"{base_id}-{letter}{n + 1}", sent=status, sent_at=sent_at,
                                     answer=rng.choice(answers) if rng.random() < 0.5 else None,
                                     adjust_sha256=sha if letter in "rk" and rng.random() < 0.8 else None,
                                     reasks=reasks, reask_plan=reask_plan))
    if rng.random() < 0.05:
        requests.append(RequestState(f"{base_id[:-2]}29-r9", sent="sent", sent_at=T0, answer=Answer.APPROVED,
                                     adjust_sha256=SHA))
    if rng.random() < 0.05:
        requests.append(RequestState(f"{'list' if base_id == TRADE else 'trade'}-{DAY}"))
    rng.shuffle(requests)
    return DayState(DAY, kind, tuple(requests), held=rng.random() < 0.5, skipped=rng.random() < 0.1,
                    unreadable=rng.random() < 0.1)


def test_order_properties_on_random_states() -> None:
    """무작위 상태 20,000개에서: 승인 없는 바뀐 안은 주문되지 않고, 글을 보낸 날 답이 없으면 주문하지 않으며,
    거절이 있으면 주문하지 않고, 대체된 요청의 승인은 쓰이지 않고, 읽지 못한 파일이 있으면 주문하지 않으며,
    다른 날의 요청이 섞이면 주문하지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    rng = random.Random(20261228)
    plans = set()
    for _ in range(20_000):
        state = _random_state(rng)
        decision = decide_order(state)
        plans.add(decision.plan)
        base_id = TRADE if state.day_kind is DayKind.APPROVAL else LIST
        valid = valid_request(state.requests, base_id)
        by_id = {r.request_id: r for r in state.requests}
        if state.unreadable or state.skipped or any(r.answer is Answer.REJECTED for r in state.requests):
            assert decision.plan is Plan.NONE
        if any(request_day(r.request_id) != DAY for r in state.requests):
            assert decision.plan is Plan.NONE  # 다른 날의 요청이 섞이면 주문하지 않는다
        if decision.plan is not Plan.NONE and valid is not None and valid.kind is RequestKind.BOT_CONFIRM:
            # -k의 승인은 다시 묻는 요청과 안이 분명할 때만 쓰인다.
            target = by_id.get(valid.reasks)
            assert target is not None and valid.reask_plan is not None
            if decision.plan is Plan.REVISED:
                assert valid.reask_plan == "revised" and target.kind is RequestKind.REVISION
                assert target.adjust_sha256 == valid.adjust_sha256 == decision.adjust_sha256
            else:
                assert valid.reask_plan == "original" and valid.adjust_sha256 is None
                assert target.kind in (RequestKind.TRADE, RequestKind.CONFIRM_ORIGINAL)
        if decision.plan is Plan.REVISED:
            chosen = by_id[decision.request_id]
            assert chosen.kind in (RequestKind.REVISION, RequestKind.BOT_CONFIRM) and chosen.answer is Answer.APPROVED
            assert chosen is valid and decision.adjust_sha256 == chosen.adjust_sha256
        if state.held and (valid is None or valid.answer is None):
            assert decision.plan is Plan.NONE
        if decision.plan is not Plan.NONE:
            assert valid is not None and decision.request_id == valid.request_id
            assert all(r.answer is None for r in state.requests if r is not valid)
            if valid.answer is None:
                assert state.day_kind is DayKind.LIST and not state.held
        if state.day_kind is DayKind.APPROVAL and decision.plan is Plan.NONE:
            assert decision.counts_as_approved is False
    assert plans == {Plan.REVISED, Plan.ORIGINAL, Plan.NONE}


@pytest.mark.parametrize(
    ("changes", "row", "accept", "held", "reply"),
    [
        ({"registered": False}, 1, False, False, None),
        ({"unreadable": True, "valid_answer": Answer.APPROVED, "closed": True}, 2, False, True, "unreadable"),
        ({"unreadable": True, "day_kind": DayKind.LIST}, 2, False, True, "unreadable"),
        ({"valid_answer": Answer.APPROVED, "now": OPEN}, 3, False, False, "approved"),
        ({"valid_answer": Answer.REJECTED}, 4, False, False, "no_order"),
        ({"skipped": True}, 4, False, False, "no_order"),
        ({"closed": True}, 5, False, False, "closed"),
        ({"morning_sent": False}, 6, False, False, "no_morning"),
        ({"morning_sent": False, "cutoff_at": None}, 6, False, False, "no_morning"),
        ({"now": SCHEDULE.cutoff_at}, 7, False, True, "cutoff"),
        ({"revisions_sent": 3}, 8, False, True, "limit"),
        ({"calls_used": 6}, 8, False, True, "limit"),
        ({"calls_used": None}, 8, False, True, "limit"),
        ({"cutoff_at": None}, 8, False, True, "limit"),
        ({"calls_used": None, "day_kind": DayKind.LIST}, 8, False, True, "limit_list"),
        ({"cutoff_at": None, "day_kind": DayKind.LIST}, 8, False, True, "limit_list"),
        ({"text_length": 501}, 9, False, True, "too_long"),
        ({}, 10, True, True, "accepted"),
    ],
)
def test_bot_text_rows(changes: dict, row: int, accept: bool, held: bool, reply) -> None:
    """2.6의 차례마다 정해진 판단과 답. 바꿀 수 없다는 답(2·3·5·6·7·8)에는 늘 /halt·/auto off가 있다.
    목록 날의 차례 8은 "버튼으로 답해 주세요"라고 하지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    base = dict(registered=True, now=T0, morning_sent=True, day_kind=DayKind.APPROVAL,
                cutoff_at=SCHEDULE.cutoff_at, text_length=20)
    decision = decide_text(BotTextState(**{**base, **changes}))
    assert (decision.row, decision.accept, decision.write_held, decision.reply) == (row, accept, held, reply)
    if row in (2, 3, 5, 6, 7, 8):
        assert "/halt" in decision.reply_text and "/auto off" in decision.reply_text
    if row == 10:
        assert "받았다는 답이 없으면" in decision.reply_text and "짧은 인사도" in decision.reply_text
    if reply == "limit_list":
        assert "버튼으로 답해" not in decision.reply_text and "누르지 않으면 오늘은 주문하지 않아요" in decision.reply_text
    if row == 1:
        assert decision.reply_text is None
    assert decision.held_reason == ({"accepted": "text", "cutoff": "cutoff", "too_long": "too_long",
                                     "limit": "limit", "limit_list": "limit",
                                     "unreadable": "unreadable"}.get(reply) if held else None)
    if held:
        HeldMark(DAY, T0, decision.held_reason)  # files.HELD_REASONS에 있다


def test_bot_holds_whenever_morning_was_sent_and_no_answer() -> None:
    """무작위 상태 5,000개에서: 등록된 사용자의 글이고 아침 메시지를 보냈으며 답도 closed도 쉬기도 없으면
    받지 않아도 늘 held를 쓴다. 상태를 읽지 못해도 held를 쓴다. 받으면 늘 held를 쓴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    rng = random.Random(44)
    for _ in range(5_000):
        state = BotTextState(
            registered=rng.random() < 0.9, now=OPEN - dt.timedelta(minutes=rng.randrange(0, 70)),
            morning_sent=rng.random() < 0.8, day_kind=rng.choice(list(DayKind)), unreadable=rng.random() < 0.1,
            valid_answer=rng.choice([None, None, None, Answer.APPROVED, Answer.REJECTED]),
            skipped=rng.random() < 0.1, closed=rng.random() < 0.1,
            cutoff_at=rng.choice([None, SCHEDULE.cutoff_at, SCHEDULE.cutoff_at]),
            revisions_sent=rng.randrange(0, 4), calls_used=rng.choice([None, 0, 3, 6]),
            text_length=rng.choice([10, 600]))
        decision = decide_text(state)
        if state.registered and (state.unreadable or (
                state.morning_sent and state.valid_answer is None and not state.closed and not state.skipped)):
            assert decision.write_held
        if decision.accept:
            assert decision.write_held
        if not state.registered:
            assert not decision.write_held and decision.reply is None


def test_bot_answer_comes_before_time_and_buttons() -> None:
    """답이 있으면 시각과 상관없이 차례 2·3이다. 버튼: 대체된 요청은 답을 쓰지 않고, 처리 중의 원래 안 승인은
    `-k` 확인을 보내며, 거절은 바로 쓴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    late = OPEN + dt.timedelta(hours=3)
    for answer, row in ((Answer.APPROVED, 3), (Answer.REJECTED, 4)):
        assert decide_text(BotTextState(registered=True, now=late, morning_sent=True, day_kind=DayKind.APPROVAL,
                                        valid_answer=answer, closed=True)).row == row
    assert decide_button(request_id=TRADE, valid_id=f"{TRADE}-r1", answer=Answer.APPROVED,
                         processing=False) is ButtonAction.SUPERSEDED
    assert decide_button(request_id=TRADE, valid_id=None, answer=Answer.REJECTED,
                         processing=False) is ButtonAction.SUPERSEDED
    assert decide_button(request_id=TRADE, valid_id=TRADE, answer=Answer.APPROVED,
                         processing=True) is ButtonAction.SEND_BOT_CONFIRM
    assert decide_button(request_id=TRADE, valid_id=TRADE, answer=Answer.REJECTED,
                         processing=True) is ButtonAction.WRITE_ANSWER
    # 새 글을 처리하는 동안에는 -r과 -c의 승인도 다시 묻고, -k의 승인은 바로 쓴다.
    for kind in ("r1", "c2"):
        assert decide_button(request_id=f"{TRADE}-{kind}", valid_id=f"{TRADE}-{kind}", answer=Answer.APPROVED,
                             processing=True) is ButtonAction.SEND_BOT_CONFIRM
        assert decide_button(request_id=f"{TRADE}-{kind}", valid_id=f"{TRADE}-{kind}", answer=Answer.APPROVED,
                             processing=False) is ButtonAction.WRITE_ANSWER
        assert decide_button(request_id=f"{TRADE}-{kind}", valid_id=f"{TRADE}-{kind}", answer=Answer.REJECTED,
                             processing=True) is ButtonAction.WRITE_ANSWER
    assert decide_button(request_id=f"{TRADE}-k1", valid_id=f"{TRADE}-k1", answer=Answer.APPROVED,
                         processing=True) is ButtonAction.WRITE_ANSWER
    assert reask_fields(_req(f"{TRADE}-r1", 3, adjust_sha256=SHA)) == (f"{TRADE}-r1", "revised", SHA)
    assert reask_fields(_req(TRADE)) == (TRADE, "original", None)
    assert reask_fields(_req(f"{TRADE}-c1", 3)) == (f"{TRADE}-c1", "original", None)
    for pressed in (_req(f"{TRADE}-r1", 3), _req(f"{TRADE}-k1", 3)):
        with pytest.raises(ValueError):
            reask_fields(pressed)
    original = bot_confirm_message(header="[매매]", deadline="09:00")
    revised = bot_confirm_message(header="[매매]", deadline="09:00", revised=True)
    assert "원래대로 주문할까요?" in original and "앞의 바뀐 안대로 주문할까요?" in revised
    assert "09:00까지 답이 없으면 오늘은 주문하지 않아요" in revised


PREVIEW = {
    "orders": [
        {"symbol": "000660", "side": "sell", "quantity": "3", "approved": True},
        {"symbol": "035720", "side": "buy", "quantity": "12", "approved": True},
        {"symbol": "005930", "side": "buy", "quantity": "10", "approved": True},
    ],
}
ORDERS = plan_orders(PREVIEW, {"000660": "SK하이닉스", "035720": "카카오", "005930": "삼성전자"})
CONTEXT = FeedbackContext(DAY, ORDERS, cutoff_at=SCHEDULE.cutoff_at)


def _texts(*pairs: tuple[int, str]) -> list[InboxText]:
    return [InboxText(DAY, n, n, T0, text) for n, text in pairs]


def _ok(seq: int, texts: list[InboxText], changes: list[dict]) -> Interpreted:
    joined = masked_joined(masked_for(ORDERS, [t.text for t in texts]))
    answer = json.dumps({"format": "roboframework.feedback-change", "format_version": 1, "changes": changes,
                         "not_understood": [], "refused": []})
    return Interpreted.ok(DAY, seq, [t.update_id for t in texts],
                          parse_answer(answer, orders=ORDERS, masked_text=joined),
                          context_sha256=context_sha256(CONTEXT))


def test_check_result_kinds() -> None:
    """다시 검사와 상한으로 CHANGED·UNCHANGED·SKIP·ASK_SKIP·INVALID·FAILED를 정한다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    texts = _texts((1, "카카오 빼"))
    changed = check_result(_ok(1, texts, [{"op": "drop", "ref": "o2"}]), context=CONTEXT, texts=texts,
                           preview=PREVIEW)
    assert changed.check is ResultCheck.CHANGED and changed.caps == {"035720": 0}
    same = check_result(_ok(1, texts, [{"op": "cap_quantity", "ref": "o2", "max_quantity": 99}]),
                        context=CONTEXT, texts=texts, preview=PREVIEW)
    assert same.check is ResultCheck.UNCHANGED
    assert check_result(_ok(1, texts, [{"op": "skip_day"}]), context=CONTEXT, texts=texts,
                        preview=PREVIEW).check is ResultCheck.SKIP
    masked = _texts((1, "010-1234-5678 하지 마"))
    assert check_result(_ok(1, masked, [{"op": "skip_day"}]), context=CONTEXT, texts=masked,
                        preview=PREVIEW).check is ResultCheck.ASK_SKIP
    assert check_result(_ok(1, texts, []), context=CONTEXT, texts=_texts((2, "x")),
                        preview=PREVIEW).check is ResultCheck.INVALID
    other = FeedbackContext(DAY, ORDERS, cutoff_at=SCHEDULE.cutoff_at + dt.timedelta(minutes=1))
    assert check_result(_ok(1, texts, []), context=other, texts=texts,
                        preview=PREVIEW).check is ResultCheck.INVALID  # cutoff_at도 목록 해시에 든다
    assert check_result(Interpreted.failed(DAY, 1, [1], "budget"), context=CONTEXT, texts=texts,
                        preview=PREVIEW).check is ResultCheck.FAILED


def _tick(**changes) -> FeedbackTick:
    return FeedbackTick(**{"now": T0, "schedule": SCHEDULE, "held": True, **changes})


def test_next_action_cases() -> None:
    """다음 할 일: 시험 회차 시작, 원래 안 확인(까닭마다), 쉬기, 기다림, no_service, 시간이 모자람.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    texts = _texts((1, "카카오 빼"))
    ok = _ok(2, texts, [{"op": "drop", "ref": "o2"}])
    older = Interpreted.failed(DAY, 1, [1], "network")
    ids = frozenset({1})
    changed = CheckedResult(ResultCheck.CHANGED)
    assert next_action(_tick(held=False)).action is NextAction.NOTHING
    assert next_action(_tick(closed=True, results=(ok,), inbox_ids=ids)).action is NextAction.NOTHING
    start = next_action(_tick(results=(older, ok), inbox_ids=ids, latest_check=changed))
    assert (start.action, start.seq, start.discard, start.dry_run_timeout) == (
        NextAction.START_DRY_RUN, 2, (1,), dt.timedelta(minutes=3))
    near = next_action(_tick(now=SCHEDULE.revision_send_limit - dt.timedelta(seconds=40), results=(ok,),
                             inbox_ids=ids, latest_check=changed))
    assert near.dry_run_timeout == dt.timedelta(seconds=40)
    assert next_action(_tick(results=(ok,), inbox_ids=ids, latest_check=changed,
                             revisions_sent=3)).reason == "revision_limit"
    for check, action, reason, asked in (
        (ResultCheck.UNCHANGED, NextAction.CONFIRM_ORIGINAL, None, False),
        (ResultCheck.SKIP, NextAction.SKIP_DAY, None, False),
        (ResultCheck.ASK_SKIP, NextAction.CONFIRM_ORIGINAL, None, True),
        (ResultCheck.INVALID, NextAction.CONFIRM_ORIGINAL, "recheck_failed", False),
    ):
        got = next_action(_tick(results=(ok,), inbox_ids=ids, latest_check=CheckedResult(check)))
        assert (got.action, got.reason, got.skip_asked) == (action, reason, asked)
    failed = next_action(_tick(results=(older,), inbox_ids=ids))
    assert (failed.action, failed.reason, failed.seq) == (NextAction.CONFIRM_ORIGINAL, "network", 1)
    late = next_action(_tick(now=SCHEDULE.no_service_at, inbox_ids=frozenset({1, 2}), handled_ids=frozenset({1})))
    assert (late.action, late.reason) == (NextAction.CONFIRM_ORIGINAL, "no_service")
    assert next_action(_tick(now=SCHEDULE.no_service_at, inbox_ids=ids,
                             no_service_sent=True)).action is NextAction.WAIT
    assert next_action(_tick()).reason == "not_read"
    assert next_action(_tick(not_read_sent=True)).action is NextAction.NOTHING
    assert next_action(_tick(no_service_sent=True)).action is NextAction.NOTHING
    assert next_action(_tick(buttons_queued=1)).action is NextAction.NOTHING
    too_late = next_action(_tick(now=SCHEDULE.revision_send_limit, results=(ok,), inbox_ids=ids, latest_check=changed))
    assert (too_late.action, too_late.reason, too_late.discard) == (NextAction.NOTIFY_TOO_LATE, "too_late", ())
    assert next_action(_tick(now=SCHEDULE.revision_send_limit, too_late_notified=True)).action is NextAction.NOTHING
    assert next_action(_tick(dry_run_running=True, results=(ok,), inbox_ids=ids)).action is NextAction.WAIT
    with pytest.raises(ValueError):
        next_action(_tick(results=(ok,), inbox_ids=ids))


def test_new_text_after_result_waits_and_over_limit_is_not_used() -> None:
    """해석 뒤 새 글이 오면 결과를 다시 검사하지 않고(recheck_failed가 아님) 그날 글 전체를 담은 결과를
    한도의 시각까지 기다린다. 글이 너무 많으면 결과가 ok여도 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    ok = _ok(1, _texts((1, "카카오 빼")), [{"op": "drop", "ref": "o2"}])
    newer = frozenset({1, 2})
    invalid = CheckedResult(ResultCheck.INVALID)
    assert next_action(_tick(results=(ok,), inbox_ids=newer, latest_check=invalid)).action is NextAction.WAIT
    at_limit = next_action(_tick(now=SCHEDULE.no_service_at, results=(ok,), inbox_ids=newer, latest_check=invalid))
    assert (at_limit.action, at_limit.reason) == (NextAction.CONFIRM_ORIGINAL, "no_service")
    over = next_action(_tick(results=(ok,), inbox_ids=frozenset({1}), latest_check=CheckedResult(ResultCheck.CHANGED),
                             inbox_over_limit=True))
    assert (over.action, over.reason, over.seq) == (NextAction.CONFIRM_ORIGINAL, "too_many", 1)
    assert next_action(_tick(inbox_ids=frozenset({1}), handled_ids=frozenset({1}),
                             inbox_over_limit=True)).action is NextAction.WAIT


def test_too_late_notifies_once_even_with_earlier_buttons() -> None:
    """REVISION_SEND_LIMIT가 지나 반영하지 못한 글이 있으면 앞의 버튼이 있어도 한 번 알리고 done은 쓰지 않는다.
    반영하지 못한 것이 없으면 알리지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    limit = SCHEDULE.revision_send_limit
    ok = _ok(2, _texts((1, "카카오 빼"), (2, "삼성전자도 빼")), [{"op": "drop", "ref": "o2"}])
    pending = dict(now=limit, results=(ok,), inbox_ids=frozenset({1, 2}), handled_ids=frozenset({1}),
                   latest_check=CheckedResult(ResultCheck.CHANGED), buttons_queued=1)
    got = next_action(_tick(**pending))
    assert (got.action, got.reason, got.seq, got.discard) == (NextAction.NOTIFY_TOO_LATE, "too_late_buttons", None, ())
    assert next_action(_tick(**pending, too_late_notified=True)).action is NextAction.NOTHING
    waiting = next_action(_tick(now=limit, inbox_ids=frozenset({3}), handled_ids=frozenset(), not_read_sent=True))
    assert (waiting.action, waiting.reason) == (NextAction.NOTIFY_TOO_LATE, "too_late_buttons")
    assert next_action(_tick(now=limit, buttons_queued=1)).action is NextAction.NOTHING
    assert after_dry_run(exit_code=0, timed_out=False, preview_ok=True, now=limit, schedule=SCHEDULE,
                         new_text=False) is DryRunOutcome.TOO_LATE
    assert "고를 버튼이 없어 주문하지 않아요" in too_late_notice(header="[매매]", list_day=True, has_button=False)
    assert "원래 요청의 버튼" in too_late_notice(header="[매매]", list_day=False, has_button=False)
    assert "앞에 보낸 버튼으로 고른 안만" in too_late_notice(header="[매매]", list_day=True, has_button=True)


def test_no_service_after_not_read() -> None:
    """not_read 확인을 보낸 뒤에 받은 글의 해석이 한도의 시각까지 오지 않으면 no_service 확인을 보낸다(한 번).
    그 뒤 시간이 모자라도 다시 알리지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    first = next_action(_tick())
    assert (first.action, first.reason) == (NextAction.CONFIRM_ORIGINAL, "not_read")
    after = dict(not_read_sent=True, buttons_queued=1, inbox_ids=frozenset({5}))
    assert next_action(_tick(**after)).action is NextAction.WAIT
    late = next_action(_tick(now=SCHEDULE.no_service_at, **after))
    assert (late.action, late.reason) == (NextAction.CONFIRM_ORIGINAL, "no_service")
    assert next_action(_tick(now=SCHEDULE.no_service_at, no_service_sent=True, **after)).action is NextAction.WAIT
    assert next_action(_tick(now=SCHEDULE.revision_send_limit, no_service_sent=True,
                             **after)).action is NextAction.NOTHING


def test_next_action_properties() -> None:
    """무작위 tick 5,000개에서: REVISION_SEND_LIMIT 뒤에는 아무것도 넣지 않고, held가 아니면 아무것도 하지
    않으며, 시험 회차는 한도 안에서 끝나고, 글이 너무 많으면 시험 회차를 시작하지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    rng = random.Random(7)
    pool = [_ok(2, _texts((1, "카카오 빼")), [{"op": "drop", "ref": "o2"}]),
            Interpreted.failed(DAY, 1, [1], "budget")]
    for _ in range(5_000):
        tick = _tick(
            now=OPEN - dt.timedelta(minutes=rng.randrange(0, 60)),
            held=rng.random() < 0.8,
            results=tuple(rng.sample(pool, rng.randrange(0, 3))),
            inbox_ids=frozenset(rng.sample([1, 2], rng.randrange(0, 3))),
            handled_ids=frozenset(rng.sample([1, 2], rng.randrange(0, 2))),
            latest_check=CheckedResult(rng.choice(list(ResultCheck))),
            buttons_queued=rng.randrange(0, 2),
            not_read_sent=rng.random() < 0.2,
            no_service_sent=rng.random() < 0.2,
            revisions_sent=rng.randrange(0, 4),
            inbox_over_limit=rng.random() < 0.1,
        )
        decision = next_action(tick)
        if tick.now >= SCHEDULE.revision_send_limit:
            assert decision.action in (NextAction.NOTHING, NextAction.NOTIFY_TOO_LATE)
        if not tick.held:
            assert decision.action is NextAction.NOTHING
        if decision.reason == "no_service":
            assert not tick.no_service_sent
        if decision.reason == "not_read":
            assert not tick.not_read_sent and not tick.no_service_sent and tick.buttons_queued == 0
        if decision.action is NextAction.START_DRY_RUN:
            assert tick.revisions_sent < 3 and not tick.inbox_over_limit
            assert tick.now + decision.dry_run_timeout <= SCHEDULE.revision_send_limit


def test_after_dry_run() -> None:
    """시험 회차의 끝: 0·3은 바뀐 안, 4는 그날을 끝냄, 그 밖·시간 초과·미리 보기 없음은 원래 안 확인.
    시험 회차 중에 새 글이 왔으면 그 안을 버린다(8.2). 4와 시간이 지남은 새 글보다 먼저다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    kwargs = dict(now=T0, schedule=SCHEDULE, new_text=False)
    for code, timed, preview in ((0, False, True), (3, False, True), (1, False, True), (None, True, False)):
        assert after_dry_run(exit_code=code, timed_out=timed, preview_ok=preview, now=T0, schedule=SCHEDULE,
                             new_text=True) is DryRunOutcome.DISCARD_NEW_TEXT
    assert after_dry_run(exit_code=4, timed_out=False, preview_ok=True, now=T0, schedule=SCHEDULE,
                         new_text=True) is DryRunOutcome.END_DAY_AUTO_OFF
    assert after_dry_run(exit_code=0, timed_out=False, preview_ok=True, now=SCHEDULE.revision_send_limit,
                         schedule=SCHEDULE, new_text=True) is DryRunOutcome.TOO_LATE
    assert after_dry_run(exit_code=0, timed_out=False, preview_ok=True, **kwargs) is DryRunOutcome.QUEUE_REVISION
    assert after_dry_run(exit_code=3, timed_out=False, preview_ok=True, **kwargs) is DryRunOutcome.QUEUE_REVISION
    assert after_dry_run(exit_code=4, timed_out=False, preview_ok=True, **kwargs) is DryRunOutcome.END_DAY_AUTO_OFF
    for code, timed, preview in ((1, False, True), (2, False, True), (None, True, False), (0, False, False)):
        assert after_dry_run(exit_code=code, timed_out=timed, preview_ok=preview,
                             **kwargs) is DryRunOutcome.CONFIRM_ORIGINAL


def test_mark_files_round_trip_and_reject_wrong(tmp_path: Path) -> None:
    """held·closed·sent·done은 쓴 대로 읽고, 틀린 판·칸·이름·심볼릭 링크는 FeedbackFileError다.
    F0의 아침 목록 표시(판 없음)는 sent로 읽는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#141-표시-파일
    """
    paths = FeedbackPaths(tmp_path / "feedback")
    assert read_held(paths, DAY) is None and read_closed(paths, DAY) is None
    assert read_sent(paths, TRADE) is None and read_done(paths, DAY, 1) is None
    held, closed = HeldMark(DAY, T0, "cutoff"), ClosedMark(DAY, T0)
    sent = SentMark(f"{TRADE}-r1", "sent", sent_at=T0, message_id=55)
    not_sent = SentMark(f"{TRADE}-c1", "not_sent", reason="answered")
    done = DoneMark(DAY, 2, T0, "revision")
    write_held(paths, held)
    write_closed(paths, closed)
    write_sent(paths, sent)
    write_sent(paths, not_sent)
    write_done(paths, done)
    assert read_held(paths, DAY) == held and read_closed(paths, DAY) == closed
    assert read_sent(paths, sent.request_id) == sent and read_sent(paths, not_sent.request_id) == not_sent
    assert read_done(paths, DAY, 2) == done
    legacy = sent_file(paths, LIST)
    legacy.write_text(json.dumps({"request_id": LIST, "sent_at": T0.isoformat()}))
    assert read_sent(paths, LIST) == SentMark(LIST, "sent", sent_at=T0)
    done_path = paths.root / "done" / f"{DAY}-2.json"
    for path, broken in (
        (paths.root / "held" / f"{DAY}.json", {"format": "roboframework.feedback-held", "format_version": 2}),
        (paths.root / "closed" / f"{DAY}.json", {"format": "x"}),
        (legacy, {"request_id": TRADE, "sent_at": T0.isoformat()}),
        (done_path, {**json.loads(done_path.read_text()), "seq": 3}),
    ):
        path.write_text(json.dumps(broken))
    for read in (lambda: read_held(paths, DAY), lambda: read_closed(paths, DAY), lambda: read_sent(paths, LIST),
                 lambda: read_done(paths, DAY, 2)):
        with pytest.raises(FeedbackFileError):
            read()
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"format": "roboframework.feedback-closed"}))
    (paths.root / "closed" / f"{DAY}.json").unlink()
    (paths.root / "closed" / f"{DAY}.json").symlink_to(target)
    with pytest.raises(FeedbackFileError):
        read_closed(paths, DAY)
    with pytest.raises(ValueError):
        SentMark(TRADE, "sent")
    with pytest.raises(ValueError):
        HeldMark(DAY, T0, "other")
    # 봇의 -k는 다시 묻는 요청과 안을 꼭 적고, revised면 그 -r의 해시가 있다.
    k_revised = SentMark(f"{TRADE}-k2", "sent", sent_at=T0, message_id=7, reasks=f"{TRADE}-r1", plan="revised",
                         adjust_sha256=SHA)
    write_sent(paths, k_revised)
    assert read_sent(paths, k_revised.request_id) == k_revised
    for bad in (dict(), dict(reasks=f"{TRADE}-r1", plan="revised"), dict(reasks=f"{TRADE}-r1", plan="original"),
                dict(reasks=TRADE, plan="revised", adjust_sha256=SHA), dict(reasks=TRADE, plan="original",
                                                                          adjust_sha256=SHA),
                dict(reasks=f"{TRADE}-k1", plan="original"), dict(reasks="trade-2026-12-27", plan="original"),
                dict(reasks=TRADE, plan="other")):
        with pytest.raises(ValueError):
            SentMark(f"{TRADE}-k3", "sent", sent_at=T0, **bad)
    with pytest.raises(ValueError):
        SentMark(f"{TRADE}-r3", "sent", sent_at=T0, reasks=TRADE, plan="original")
    (paths.root / "sent" / f"{TRADE}-k4.json").write_text(json.dumps(
        {"format": "roboframework.feedback-sent", "format_version": 1, "request_id": f"{TRADE}-k4",
         "status": "sent", "sent_at": T0.isoformat()}))
    with pytest.raises(FeedbackFileError):
        read_sent(paths, f"{TRADE}-k4")  # 해시와 대상이 빠진 -k는 읽지 못한 것이다
    for reason in ("limit", "unreadable"):
        write_held(paths, HeldMark(DAY, T0, reason))
        assert read_held(paths, DAY).reason == reason
    assert read_calls_used(paths, DAY) == 0
    paths.state_file(DAY).parent.mkdir(parents=True, exist_ok=True)
    paths.state_file(DAY).write_text(json.dumps({
        "format": "roboframework.feedback-state", "format_version": 1, "day": DAY,
        "entries": [{"seq": 1, "update_ids": [1], "status": "written", "called": True},
                    {"seq": 2, "update_ids": [1, 2], "status": "written", "called": False}]}))
    assert read_calls_used(paths, DAY) == 1
    paths.state_file(DAY).write_text("{broken")
    assert read_calls_used(paths, DAY) is None


def test_scan_sent_finds_the_day_requests(tmp_path: Path) -> None:
    """sent/를 훑어 그날의 요청 표시를 모두 읽는다(봇이 보낸 -k 포함). 다른 날은 넣지 않고, 틀린 이름·모양·링크는
    읽지 못한 수로 센다.

    @doc: knowledge/semantic/design/EngineFeedback.md#141-표시-파일
    """
    paths = FeedbackPaths(tmp_path / "feedback")
    assert scan_sent(paths, DAY).marks == {} and scan_sent(paths, DAY).readable
    k1 = SentMark(f"{TRADE}-k1", "sent", sent_at=T0, reasks=TRADE, plan="original")
    r1 = SentMark(f"{TRADE}-r1", "not_sent", reason="send_failed")
    for mark in (k1, r1, SentMark("trade-2026-12-29-k1", "sent", sent_at=T0, reasks="trade-2026-12-29",
                                  plan="original")):
        write_sent(paths, mark)
    scan = scan_sent(paths, DAY)
    assert dict(scan.marks) == {k1.request_id: k1, r1.request_id: r1} and scan.readable
    assert next_request_id(TRADE, "k", tuple(scan.marks)) == f"{TRADE}-k2"
    (paths.root / "sent" / f"{TRADE}-k2.json").write_text("{broken")
    (paths.root / "sent" / f"{TRADE}-zz.json").write_text("{}")
    target = tmp_path / "elsewhere.json"
    target.write_text(json.dumps({"request_id": f"{TRADE}-k3", "sent_at": T0.isoformat()}))
    (paths.root / "sent" / f"{TRADE}-k3.json").symlink_to(target)
    scan = scan_sent(paths, DAY)
    assert scan.unreadable == 3 and not scan.readable and set(scan.marks) == {k1.request_id, r1.request_id}


def test_decide_does_not_import_order_path() -> None:
    """판단 모듈은 broker·trading·risk를 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#146-테스트
    """
    code = (
        "import sys, roboframework.feedback.decide\n"
        "print([m for m in sys.modules if m.split('.')[:2] in "
        "(['roboframework','broker'], ['roboframework','trading'], ['roboframework','risk'])])\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_next_request_id_avoids_bot_state_names() -> None:
    """봇이 보낸 뒤 sent 표시를 쓰기 전에 죽어 텔레그램 연결의 상태 파일에만 남은 이름도 피한다. 날짜가 다르거나
    요청 이름이 아닌 것은 건너뛴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#147-서비스가-부르는-차례
    """
    bot = {f"{TRADE}-r2", f"{TRADE}-k4", "trade-2026-12-27-r9", "rebalance-2026-12-28", f"{TRADE}-rx"}
    assert next_request_id(TRADE, "r", (f"{TRADE}-r1",), bot_ids=bot) == f"{TRADE}-r3"
    assert next_request_id(TRADE, "k", (), bot_ids=bot) == f"{TRADE}-k5"
    assert next_request_id(TRADE, "c", (), bot_ids=bot) == f"{TRADE}-c1"


def test_recover_sent_from_bot_state() -> None:
    """sent 표시가 없는 그날의 이름은 남은 메시지 번호로 sent를 다시 쓰고(보낸 시각은 다시 켠 시각), `-k`는 무엇을
    묻는지 모르므로 not_sent(unrecorded)다. 메운 `-r`이 유효한 요청이 된다. 시계가 뒤로 가도 앞의 표시보다 늦다.

    @doc: knowledge/semantic/design/EngineFeedback.md#147-서비스가-부르는-차례
    """
    now = OPEN - dt.timedelta(minutes=20)
    old = SentMark(f"{TRADE}-r1", "sent", sent_at=now - dt.timedelta(minutes=5), message_id=10)
    bot = {TRADE: 9, f"{TRADE}-r1": 10, f"{TRADE}-r2": 11, f"{TRADE}-k1": 12, "trade-2026-12-27": 3, "x": 1}
    first = SentMark(TRADE, "sent", sent_at=now - dt.timedelta(minutes=10))
    sent = {TRADE: first, f"{TRADE}-r1": old}
    marks = recover_sent(day=DAY, bot_messages=bot, sent=sent, now=now)
    assert marks == (SentMark(f"{TRADE}-k1", "not_sent", reason="unrecorded"),
                     SentMark(f"{TRADE}-r2", "sent", sent_at=now, message_id=11))
    assert recover_sent(day=DAY, bot_messages={}, sent={}, now=now) == ()
    back = recover_sent(day=DAY, bot_messages=bot, sent=sent, now=now - dt.timedelta(hours=1))
    assert back[1].sent_at == old.sent_at + dt.timedelta(seconds=1)
    requests = (_req(TRADE), _req(f"{TRADE}-r1", 35), _req(f"{TRADE}-r2", 40), _req(f"{TRADE}-k1"))
    assert valid_request(requests, TRADE).request_id == f"{TRADE}-r2"


def test_text_processing_until_its_button_is_sent() -> None:
    """새 글의 결과로 만든 `-r`·`-c`를 아직 보내지 않았거나 보내지 못했으면 그 글은 처리 중이고, 앞 안의 승인은
    다시 묻는다. REVISION_SEND_LIMIT 뒤에도 같다(시각을 받지 않는다).

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    now = OPEN - dt.timedelta(minutes=10)
    r1, c2 = f"{TRADE}-r1", f"{TRADE}-c2"
    done = dict(inbox_ids=frozenset({1}), handled_ids=frozenset({1}))
    assert texts_processing(**done, text_requests=(), sent={}) is False
    assert texts_processing(inbox_ids=frozenset({1, 2}), handled_ids=frozenset({1}), text_requests=(), sent={})
    assert texts_processing(**done, text_requests=(r1,), sent={}) is True
    failed = {c2: SentMark(c2, "not_sent", reason="send_failed")}
    assert texts_processing(**done, text_requests=(c2,), sent=failed) is True
    assert texts_processing(**done, text_requests=(r1,), sent={r1: SentMark(r1, "sent", sent_at=now)}) is False
    answered = {c2: SentMark(c2, "not_sent", reason="answered")}
    assert texts_processing(**done, text_requests=(c2,), sent=answered) is False
    with pytest.raises(ValueError):
        texts_processing(**done, text_requests=(f"{TRADE}-k1",), sent={})
    processing = texts_processing(**done, text_requests=(c2,), sent=failed)
    assert decide_button(request_id=TRADE, valid_id=TRADE, answer=Answer.APPROVED,
                         processing=processing) is ButtonAction.SEND_BOT_CONFIRM


def test_button_when_state_unreadable() -> None:
    """상태를 읽지 못하면 승인은 받지 않고(답 파일을 쓰지 않음) 그렇다고 답하며, 거절은 쓴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    for request_id in (TRADE, f"{TRADE}-r1", f"{TRADE}-c1", f"{TRADE}-k1"):
        assert decide_button(request_id=request_id, valid_id=None, answer=Answer.APPROVED, processing=False,
                             unreadable=True) is ButtonAction.UNREADABLE
        assert decide_button(request_id=request_id, valid_id=request_id, answer=Answer.REJECTED, processing=True,
                             unreadable=True) is ButtonAction.WRITE_ANSWER
    assert "받지 못했어요" in BUTTON_UNREADABLE_REPLY and "/halt" in BUTTON_UNREADABLE_REPLY


def test_too_late_after_an_answer_says_that_answer() -> None:
    """이미 승인하거나 거절한 뒤의 너무 늦은 알림은 그 답에 맞는 글이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    limit = SCHEDULE.revision_send_limit
    waiting = dict(now=limit, inbox_ids=frozenset({3}), handled_ids=frozenset(), buttons_queued=1)
    for answered in ("approved", "rejected"):
        got = next_action(_tick(**waiting, answered=answered))
        assert (got.action, got.reason) == (NextAction.NOTIFY_TOO_LATE, f"too_late_{answered}")
    assert next_action(_tick(**waiting)).reason == "too_late_buttons"
    with pytest.raises(ValueError):
        _tick(answered="expired")
    approved = too_late_notice(header="[매매]", list_day=False, has_button=True, answered="approved")
    rejected = too_late_notice(header="[매매]", list_day=True, has_button=False, answered="rejected")
    assert "이미 승인한 안으로 주문해요" in approved and "버튼을 누르지 않으면" not in approved
    assert "이미 거절했으므로 오늘은 주문하지 않아요" in rejected
    with pytest.raises(ValueError):
        too_late_notice(header="[매매]", list_day=True, has_button=False, answered="maybe")
