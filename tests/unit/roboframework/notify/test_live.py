"""모의와 실전을 가르는 글과 버튼 roboframework.notify.live를 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from roboframework.broker.client import AccountMode, OrderSide
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.notify import (
    LIVE_BUTTONS,
    ConfirmationAnswer,
    Decision,
    LiveBundleChange,
    LiveOrder,
    TelegramBot,
    account_of_request,
    auto_off_answer,
    halt_answer,
    live_approval,
    live_auto_on_refused,
    live_bundle_answer,
    live_limit_reached,
    live_not_approved,
    live_permit_ended,
    live_permit_ending,
    live_sell_plan,
    live_sold_out,
    live_trial,
    live_unsold,
    read_rollback_button,
    resume_which_account,
    rollback_button,
)
from roboframework.trading.live_guard import live_request_id

DAY = date(2026, 12, 28)
NOW = datetime(2026, 12, 27, 23, 0, tzinfo=UTC)
UNTIL = NOW + timedelta(minutes=50)
CHAT = 424242
PAPER_ID = "trade-2026-12-28"
LIVE_ID = "live-trade-2026-12-28-1a2b3c4d"
SELL = LiveOrder(name="가나전자", side=OrderSide.SELL, quantity=Decimal(3), amount=Decimal(210000))
BUY = LiveOrder(name="다라화학", side=OrderSide.BUY, quantity=Decimal(1200), amount=Decimal("1500000.4"))

LIVE_TEXTS = {
    "approval": live_approval(DAY, UNTIL, [SELL, BUY], changed_day=2),
    "trial": live_trial(DAY, [SELL, BUY]),
    "sell": live_sell_plan(DAY, [SELL]),
    "sell_nothing": live_sell_plan(DAY, []),
    "no_answer": live_not_approved(DAY, rejected=False),
    "rejected": live_not_approved(DAY, rejected=True),
    "halt": halt_answer(paper_stopped=True, live_stopped=True),
    "halt_live_failed": halt_answer(paper_stopped=True, live_stopped=False),
    "halt_paper_failed": halt_answer(paper_stopped=False, live_stopped=True),
    "halt_both_failed": halt_answer(paper_stopped=False, live_stopped=False),
    "halt_live_unknown": halt_answer(paper_stopped=True, live_stopped=None),
    "halt_live_unknown_paper_failed": halt_answer(paper_stopped=False, live_stopped=None),
    "resume": resume_which_account(),
    "auto": auto_off_answer(paper_off=True, live_off=True),
    "auto_live_failed": auto_off_answer(paper_off=True, live_off=False),
    "auto_paper_failed": auto_off_answer(paper_off=False, live_off=True),
    "auto_both_failed": auto_off_answer(paper_off=False, live_off=False),
    "auto_on": live_auto_on_refused(),
    "ending": live_permit_ending(DAY, 5),
    "last_day": live_permit_ending(DAY, 0),
    "ended": live_permit_ended(DAY),
    **{f"bundle_{change}": live_bundle_answer(change) for change in LiveBundleChange},
    "unsold": live_unsold(DAY, 4),
    "sold_out": live_sold_out(DAY),
    "limit": live_limit_reached(DAY, "하루 손실 한도"),
}


@pytest.mark.parametrize("name", LIVE_TEXTS)
def test_first_line_says_real_money(name: str) -> None:
    """어느 글이든 첫 줄에 실전과 실제 돈이라는 말이 있다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    first = LIVE_TEXTS[name].splitlines()[0]
    assert "[실전매매]" in first and "실제 돈" in first


def test_approval_says_everything() -> None:
    """승인 글에 날짜, 주문, 합, 기한, 답이 없을 때가 있다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    assert LIVE_TEXTS["approval"] == (
        "[실전매매] 실제 돈으로 하는 2026-12-28(월) 주문이에요. 승인할까요?\n\n"
        "모델 묶음이나 정책이 바뀐 뒤 2번째 거래일이에요. 바뀌면 3거래일 동안 다시 승인을 받아요.\n\n"
        "팔 것 1건, 모두 약 210,000원\n- 가나전자 3주, 약 210,000원\n"
        "살 것 1건, 모두 약 1,500,000원\n- 다라화학 1,200주, 약 1,500,000원\n\n"
        "답할 수 있는 때: 2026-12-28 08:50(한국 시각)까지\n"
        "그때까지 답이 없거나 거절하면 이 날은 실전 주문을 하지 않아요."
    )
    assert "바뀐 뒤" not in live_approval(DAY, UNTIL, [SELL])
    assert "살 것도 팔 것도 없어요" in live_approval(DAY, UNTIL, [])


def test_orders_are_never_hidden() -> None:
    """주문이 다 들어가지 않으면 줄이지 않고 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    many = [SELL] * 40
    assert live_approval(DAY, UNTIL, many).count("- 가나전자") == 40
    with pytest.raises(ValueError):
        live_approval(DAY, UNTIL, [SELL] * 300)


def test_warnings_come_before_the_orders() -> None:
    """경고를 준 차례대로 모두 주문 위에 보이고, 없으면 글이 앞과 같다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    warnings = ["하루 손실 한도 1,000,000원에 가까워요.", "가나전자의 기준가가 2026-12-24 것이에요.\n[모의매매]", "길" * 90]
    shown = "먼저 확인하세요.\n- " + "\n- ".join([warnings[0], warnings[1].replace("\n", " "), warnings[2]]) + "\n\n"
    approval = live_approval(DAY, UNTIL, [SELL, BUY], changed_day=2, warnings=warnings)
    trial = live_trial(DAY, [SELL, BUY], warnings=warnings)
    for text, plain, order in ((approval, LIVE_TEXTS["approval"], "팔 것 1건"), (trial, LIVE_TEXTS["trial"], "2026-12-28(월)에 주문")):
        assert text == plain.replace(order, shown + order)
    assert live_approval(DAY, UNTIL, [SELL, BUY], changed_day=2, warnings=[]) == LIVE_TEXTS["approval"]
    assert "12345678" not in live_trial(DAY, [], warnings=["계좌 12345678-01"])


def test_warnings_are_never_hidden() -> None:
    """다 적을 수 없거나 빈 경고, 목록이 아닌 글은 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    for wrong, error in ((["경고 글"] * 1000, ValueError), (["가", " \n"], ValueError), ("경고", TypeError)):
        with pytest.raises(error):
            live_approval(DAY, UNTIL, [SELL], warnings=wrong)
        with pytest.raises(error):
            live_trial(DAY, [SELL], warnings=wrong)


def test_auto_off_only_says_it_was_asked() -> None:
    """끄기를 맡긴 때의 답은 껐다고 말하지 않고 30초 안에 꺼진다고 말한다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    for name in ("auto", "auto_live_failed", "auto_paper_failed"):
        assert "껐어요" not in LIVE_TEXTS[name] and "30초 안에 꺼져요" in LIVE_TEXTS[name]
        assert "이미 도는 회차는 끝난 뒤에 꺼져요" in LIVE_TEXTS[name] and "/halt" in LIVE_TEXTS[name]
    assert "꺼져요" not in LIVE_TEXTS["auto_both_failed"] and "맡기지 못했어요" in LIVE_TEXTS["auto_both_failed"]


def test_texts_say_the_decided_limits() -> None:
    """정해진 말이 글마다 있다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    assert LIVE_TEXTS["trial"].startswith("[실전매매] 시험") and "주문은 없어요" in LIVE_TEXTS["trial"]
    assert "승인을 묻지 않고" in LIVE_TEXTS["sell"]
    assert "컴퓨터의 명령으로만" in LIVE_TEXTS["auto_on"]
    assert "저절로 늘어나지 않아요" in LIVE_TEXTS["ending"] and "저절로 늘어나지 않아요" in LIVE_TEXTS["ended"]
    assert "5거래일" in LIVE_TEXTS["ending"] and "오늘이 마지막" in LIVE_TEXTS["last_day"]
    assert all("주문을 켜지 않아요" in live_bundle_answer(change) for change in LiveBundleChange)
    assert "live leave" in LIVE_TEXTS["bundle_to_cash"] and "live leave" in LIVE_TEXTS["unsold"]
    assert "그 자리에서 끊지 못해요" in LIVE_TEXTS["limit"] and "다음 날 더 사지 않게" in LIVE_TEXTS["limit"]
    assert "아무것도 풀지 않았어요" in LIVE_TEXTS["resume"] and "실전은 컴퓨터에서 풀어요" in LIVE_TEXTS["resume"]
    assert LIVE_TEXTS["sell"].endswith("팔지 않으려면 /halt 를 보내세요. 모의도 함께 멈춰요.")


def test_a_day_without_sells_says_one_thing() -> None:
    """팔 것이 없는 날에는 판다는 말도 막는 법도 적지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    text = LIVE_TEXTS["sell_nothing"]
    assert "팔 것이 없어요" in text and "주문하지 않아요" in text
    assert "팔아요" not in text and "팔 것이에요" not in text and "/halt" not in text and "살 것" not in text


@pytest.mark.parametrize("answer", [halt_answer, auto_off_answer])
def test_first_line_names_the_account_that_did_not_stop(answer: Any) -> None:
    """멈추지 못한 계좌를 첫 줄에 말하고 모르는 값은 멈추지 못한 것이다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    paper, live = ("paper_stopped", "live_stopped") if answer is halt_answer else ("paper_off", "live_off")
    text = answer(**{paper: True, live: False}, steps="docker stop trader")
    assert "[실전매매] 실제 돈" in text.splitlines()[0].split("못했어요")[0]
    assert "[모의매매]" not in text.splitlines()[0].split("못했어요")[0]
    assert text.endswith("docker stop trader")
    first = answer(**{paper: False, live: True}).splitlines()[0]
    assert "[모의매매]" in first.split("못했어요")[0] and "[실전매매]" not in first.split("못했어요")[0]
    first = answer(**{paper: False, live: False}).splitlines()[0].split("못했어요")[0]
    assert "[모의매매]" in first and "[실전매매]" in first
    assert "못했어요" not in answer(**{paper: True, live: True})
    # 모르는 값은 멈추지 못한 것이고, 할 일이 틀려도 답은 나온다.
    # /halt의 None만 모름이고 따로 답한다.
    for unknown in (0, 1, "yes", *([None] if answer is auto_off_answer else [])):
        assert answer(**{paper: True, live: unknown}, steps=None) == answer(**{paper: True, live: False})


def test_an_unconfirmed_live_halt_is_neither_stopped_nor_failed() -> None:
    """실전의 정지를 확인하지 못했으면 멈췄다고도 멈추지 못했다고도 하지 않고 할 일을 적는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    assert halt_answer(paper_stopped=True, live_stopped=None, steps="docker stop trader") == (
        "[실전매매] 실제 돈을 멈췄는지 아직 확인하지 못했어요! 주문이 나갈 수 있어요. [모의매매]는 멈췄어요.\n"
        "실전의 정지는 계속 해 보고 있고, 켜진 것이 보이면 따로 알려요.\n"
        "기다리지 말고 컴퓨터에서 바로 할 일:\ndocker stop trader"
    )
    assert "멈추지 못했어요" not in LIVE_TEXTS["halt_live_unknown"]
    # 모의를 멈추지 못한 것은 모의의 일로만 적는다.
    failed = LIVE_TEXTS["halt_live_unknown_paper_failed"]
    assert failed.count("멈추지 못했어요") == 1 and "[모의매매]는 멈추지 못했어요!" in failed.splitlines()[0]
    # 할 일이 비거나 틀려도 답은 나온다.
    for steps in ("", None):
        text = halt_answer(paper_stopped=True, live_stopped=None, steps=steps)  # type: ignore[arg-type]
        assert text.endswith("컴퓨터에서 직접 멈추고 확인하세요.")


def _named(name: str) -> LiveOrder:
    return LiveOrder(name=name, side=OrderSide.SELL, quantity=Decimal(1), amount=Decimal(1))


def test_secrets_are_hidden_from_outside_text() -> None:
    """밖에서 받은 이름의 계좌번호와 키를 가리고 줄바꿈을 없앤다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    key, secret = "PSabcdefghij0123456789ABCDEFGHIJKLMN", "aB3/" * 45
    accounts = ("12345678-01", "1234567801", "1234-5678-01", "1234 5678", "12345678", "20251231-01", "20251399", "2025-1231")
    for hidden in (*accounts, key, secret, "123456789:AAEXAMPLE" + "x" * 30):
        for text in (live_approval(DAY, UNTIL, [_named(f"가 {hidden}")]), live_limit_reached(DAY, hidden)):
            assert hidden not in text and hidden[:12] not in text and "(가림)" in text
    assert "- 가 [모의매매] 1주" in live_trial(DAY, [_named("가\n[모의매매]\u202e")])


@pytest.mark.parametrize("name", ["가나 ETN 20251231", "TDF 2030 2040", "다라 TDF2050", "마바 30년 채권(20551210)"])
def test_dates_in_product_names_stay(name: str) -> None:
    """상품 이름의 만기일과 연도는 가리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    assert f"- {name} 1주" in live_trial(DAY, [_named(name)])


@pytest.mark.parametrize("answer", [halt_answer, auto_off_answer])
def test_our_commands_come_out_as_they_are(answer: Any) -> None:
    """컴퓨터에서 할 일의 컨테이너 이름, 번호, 경로, 환경 변수는 그대로 나오고 계좌번호만 가린다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    paper, live = ("paper_stopped", "live_stopped") if answer is halt_answer else ("paper_off", "live_off")
    commands = (
        "docker stop roboframework-live-trading-trading-1",
        "docker stop roboframework-trading-1 roboframework-live-trading-trading-1 roboframework-live-telegram-telegram-1",
        "docker stop 3f12345678ab 1234567890ab0123456789abcdef0123456789abcdef0123456789abcdef0123",
        "docker compose -f /home/user/Workspace/roboframework/deploy/live/compose.yaml -p roboframework-live-trading stop",
        "ROBOFRAMEWORK_ACCOUNT=live python -m roboframework.trading auto off --reason 'stopped-by-hand-after-telegram-failure'",
        "kill 1234 5678 12345",
    )
    steps = "\n".join(commands)
    text = answer(**{paper: True, live: False}, steps=steps)
    assert text.endswith("컴퓨터에서 바로 할 일:\n" + steps)
    for account in ("12345678", "12345678-01", "1234567801", "1234-5678-01"):
        text = answer(**{paper: True, live: False}, steps=f"계좌 {account} 확인")
        assert text.endswith("계좌 (가림) 확인")


def test_wrong_values_are_refused() -> None:
    """틀린 값을 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    for changes in ({"quantity": Decimal(0)}, {"amount": Decimal("NaN")}):
        with pytest.raises(ValueError):
            LiveOrder(**({"name": "가", "side": OrderSide.BUY, "quantity": Decimal(1), "amount": Decimal(1)} | changes))
    with pytest.raises(ValueError):
        live_sell_plan(DAY, [SELL, BUY])
    for days in (-1, 6, True):
        with pytest.raises(ValueError):
            live_permit_ending(DAY, days)
    for changed in (0, 4, True):
        with pytest.raises(ValueError):
            live_approval(DAY, UNTIL, [SELL], changed_day=changed)
    with pytest.raises(ValueError):
        live_approval(DAY, datetime(2026, 12, 28, 8), [SELL])
    with pytest.raises(ValueError):
        live_unsold(DAY, 0)


@pytest.mark.parametrize(
    ("request_id", "account"),
    [
        (PAPER_ID, AccountMode.PAPER),
        ("trade-2026-12-28-r1", AccountMode.PAPER),
        ("trade-2026-12-28-c12", AccountMode.PAPER),
        ("trade-2026-12-28-k1", AccountMode.PAPER),
        ("list-2026-12-28", AccountMode.PAPER),
        ("list-2026-12-28-r2", AccountMode.PAPER),
        (LIVE_ID, AccountMode.LIVE),
        (live_request_id(DAY, "9f" * 32), AccountMode.LIVE),
        ("live-trade-2026-12-28", None),
        ("live-trade-2026-12-28-1A2B3C4D", None),
        ("live-trade-2026-12-28-1a2b3c4d-k1", None),
        ("live-trade-2026-02-30-1a2b3c4d", None),
        ("live-list-2026-12-28-1a2b3c4d", None),
        ("trade-2026-12-28-1a2b3c4d", None),
        ("trade-2026-02-30", None),
        ("trade-2026-12-28\n", None),
        ("xlive-trade-2026-12-28-1a2b3c4d", None),
        ("send-test-20261228", None),
        ("", None),
        (None, None),
    ],
)
def test_request_id_tells_the_account(request_id: object, account: AccountMode | None) -> None:
    """요청 번호의 꼴로 계좌를 가르고 모르는 꼴은 None이다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    assert account_of_request(request_id) is account


def test_rollback_button_carries_the_account() -> None:
    """되돌리기 버튼의 계좌 글자를 붙이고 읽는다. 정한 꼴이 아니면 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    old = "rt:b:2026-12:0123456789abcdef"
    assert rollback_button(old, AccountMode.PAPER) == old + ":p"
    assert rollback_button(old, AccountMode.LIVE) == old + ":l"
    for account in AccountMode:
        marked = rollback_button(old, account)
        assert read_rollback_button(marked) == (old, account) and len(marked.encode()) <= 64
    assert read_rollback_button(old) == (old, AccountMode.PAPER)
    broken = [
        old + ":x", old + ":L", old + ":", old + ":p:l", old + ":live", old + "\n", old[:-1], old + "0", old.upper(),
        "rt:b:2026-13:0123456789abcdef", "rt:b:0123456789abcdef:2026-12", "rt:b:0123456789abcdef", "rt:b:", "ag:stop",
        "rt:c:2026-12:0123456789abcdef",
    ]
    for wrong in (*broken, None):
        assert read_rollback_button(wrong) is None, wrong
    for wrong in (*broken, old + ":p", old + ":l"):
        with pytest.raises(ValueError):
            rollback_button(wrong, AccountMode.LIVE)


class _Telegram:
    def __init__(self) -> None:
        self.bodies: list[tuple[str, bytes]] = []
        self.updates: list[dict[str, Any]] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        method = request.url.rsplit("/", 1)[-1]
        self.bodies.append((method, request.body or b""))
        result: object = True
        if method == "getUpdates":
            result, self.updates = self.updates, []
        elif method == "sendMessage":
            result = {"message_id": 50 + len(self.bodies), "chat": {"id": CHAT}, "date": 0}
        return HttpResponse(status=200, body=json.dumps({"ok": True, "result": result}).encode())

    def press(self, update_id: int, data: str) -> None:
        message = {"message_id": 1, "date": 1, "chat": {"id": CHAT}}
        query = {"id": f"cb-{update_id}", "from": {"id": CHAT}, "message": message, "data": data}
        self.updates.append({"update_id": update_id, "callback_query": query})

    def sent(self) -> list[bytes]:
        return [body for method, body in self.bodies if method == "sendMessage"]


@pytest.fixture
def fake() -> _Telegram:
    """가짜 텔레그램.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return _Telegram()


@pytest.fixture
def bot(tmp_path: Path, fake: _Telegram) -> TelegramBot:
    """쌓인 것 버리기를 마친 봇.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    made = TelegramBot(
        token="123456789:AAEXAMPLEtokenEXAMPLEtoken0000000000",
        chat_id=CHAT,
        state_path=tmp_path / "state.json",
        http=fake,
        clock=lambda: NOW,
        monotonic=lambda: 0.0,
        sleep=lambda seconds: None,
    )
    made.poll(timeout=0)
    return made


@pytest.mark.parametrize("live_first", [True, False])
@pytest.mark.parametrize(("paper_choice", "live_choice"), [("a", "r"), ("r", "a")])
def test_two_accounts_on_one_day_do_not_mix(
    bot: TelegramBot, fake: _Telegram, live_first: bool, paper_choice: str, live_choice: str
) -> None:
    """같은 날 두 계좌에 물어 엇갈려 눌러도 섞이지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    bot.send_confirmation(PAPER_ID, "[모의매매] 주문할까요?", expires_at=UNTIL)
    bot.send_confirmation(LIVE_ID, LIVE_TEXTS["approval"], expires_at=UNTIL, buttons=LIVE_BUTTONS)
    row = json.loads(fake.sent()[1])["reply_markup"]["inline_keyboard"][0]
    assert row == [
        {"text": "실전 승인", "callback_data": f"a:{LIVE_ID}"},
        {"text": "실전 거절", "callback_data": f"r:{LIVE_ID}"},
    ]
    assert all(len(cell["callback_data"].encode()) <= 64 for cell in row)
    presses = [f"{paper_choice}:{PAPER_ID}", f"{live_choice}:{LIVE_ID}"]
    for number, data in enumerate(reversed(presses) if live_first else presses, start=5):
        fake.press(number, data)
    answers = [event for event in bot.poll(timeout=0) if isinstance(event, ConfirmationAnswer)]
    assert {account_of_request(answer.request_id): answer.decision for answer in answers} == {
        AccountMode.PAPER: Decision.APPROVED if paper_choice == "a" else Decision.REJECTED,
        AccountMode.LIVE: Decision.APPROVED if live_choice == "a" else Decision.REJECTED,
    }


def test_answering_one_account_leaves_the_other_open(bot: TelegramBot, fake: _Telegram) -> None:
    """모의에 답해도 실전의 요청은 열려 있다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    bot.send_confirmation(PAPER_ID, "[모의매매] 주문할까요?", expires_at=UNTIL)
    bot.send_confirmation(LIVE_ID, LIVE_TEXTS["approval"], expires_at=UNTIL, buttons=LIVE_BUTTONS)
    fake.press(5, f"a:{PAPER_ID}")
    bot.poll(timeout=0)
    # 답한 요청은 닫히지 않는다(거짓). 실전의 요청은 아직 답을 받는다.
    assert bot.close_confirmation(PAPER_ID, "닫음") is False
    fake.press(6, f"r:{LIVE_ID}")
    (answer,) = bot.poll(timeout=0)
    assert isinstance(answer, ConfirmationAnswer)
    assert (answer.request_id, answer.decision) == (LIVE_ID, Decision.REJECTED)


@pytest.mark.parametrize(
    ("request_id", "text", "buttons"),
    [
        (LIVE_ID, "[실전매매] 실제 돈", ("승인", "거절")),
        (LIVE_ID, "[모의매매] 주문할까요?", LIVE_BUTTONS),
        (LIVE_ID, "[실전매매] 실제 돈", ("실전 거절", "실전 승인")),
        ("live-trade-2026-12-28", "[실전매매] 실제 돈", LIVE_BUTTONS),
        (PAPER_ID, "[모의매매] 주문할까요?", LIVE_BUTTONS),
        (PAPER_ID, "[모의매매] 주문할까요?", ("", "거절")),
    ],
)
def test_mixed_up_request_is_not_sent(
    bot: TelegramBot, fake: _Telegram, request_id: str, text: str, buttons: tuple[str, str]
) -> None:
    """모의처럼 보이는 실전의 요청과 거꾸로 된 것을 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    with pytest.raises(ValueError):
        bot.send_confirmation(request_id, text, expires_at=UNTIL, buttons=buttons)
    assert fake.sent() == [] and not bot.confirmations()


def test_paper_request_body_is_the_same_bytes_as_before(bot: TelegramBot, fake: _Telegram) -> None:
    """모의 요청의 본문이 앞의 코드가 보낸 것과 같다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    bot.send_confirmation(PAPER_ID, "주문할까요?", expires_at=UNTIL)
    # 이 일 전의 코드가 보낸 본문이다.
    body = (
        '{"chat_id": 424242, "text": "주문할까요?\\n\\n\\\\(만료: 2026\\\\-12\\\\-28 08:50 KST\\\\)", '
        '"parse_mode": "MarkdownV2", "reply_markup": {"inline_keyboard": '
        '[[{"text": "승인", "callback_data": "a:trade-2026-12-28"}, '
        '{"text": "거절", "callback_data": "r:trade-2026-12-28"}]]}}'
    )
    assert fake.sent() == [body.encode()]
