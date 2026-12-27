"""모의와 실전을 가르는 텔레그램의 글과 버튼. 값만 받고 파일, 환경 변수, 텔레그램을 건드리지 않는다.

@doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
"""

import enum
import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from roboframework.broker.client import AccountMode, OrderSide
from roboframework.market import Market, require_aware

# @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
PAPER_HEAD = "[모의매매]"
# @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
LIVE_HEAD = "[실전매매]"
# @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
LIVE_TRIAL_HEAD = "[실전매매] 시험"
# (승인, 거절) 버튼의 글.
PAPER_BUTTONS = ("승인", "거절")
# @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
LIVE_BUTTONS = ("실전 승인", "실전 거절")
LIVE_REQUEST_START = "live-"
# 허가가 끝나기 이만큼의 거래일 앞부터 날마다 알린다.
# @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
PERMIT_NOTICE_DAYS = 5
_ASK_DAYS = 3

_KST = Market.KR.timezone
_DAY = r"(\d{4}-\d{2}-\d{2})"
_PAPER_REQUEST = re.compile(rf"(?:trade|list)-{_DAY}(?:-[rck][1-9][0-9]{{0,3}})?", re.ASCII)
_LIVE_REQUEST = re.compile(rf"live-trade-{_DAY}-[0-9a-f]{{8}}", re.ASCII)

# 달과 묶음 지문의 앞 16자. 끝의 계좌 글자는 옛 버튼에 없다.
_ROLLBACK = re.compile(r"(rt:b:\d{4}-(?:0[1-9]|1[0-2]):[0-9a-f]{16})(?::([pl]))?", re.ASCII)
_LETTERS = {AccountMode.PAPER: "p", AccountMode.LIVE: "l"}

_TEXT_LIMIT = 4000  # 텔레그램의 한도 4,096에서 만료 줄의 자리를 뺐다.
_NAME_LIMIT = 40
_STEPS_LIMIT = 1500
# 밖에서 받은 이름에서 가릴 것: 계좌번호(8자리나 10자리, 사이에 줄표나 빈칸이 있어도), 긴 숫자, 키처럼 보이는 긴 글자.
_SECRETS = re.compile(
    r"[A-Za-z0-9+/=_-]{100,}|(?<!\d)\d{4}[- ]?\d{4}(?:[- ]?\d{2})?(?!\d)|\d{8,}|[A-Za-z0-9+_=-]{32,}",
    re.ASCII,
)
# 할 일(steps)은 우리 코드가 쓰는 글이라 계좌번호만 가린다. 컨테이너의 이름과 번호, 프로세스 번호는 그대로 둔다.
_ACCOUNT = re.compile(r"(?<![0-9A-Za-z])\d{4}-?\d{4}(?:-?\d{2})?(?![0-9A-Za-z])", re.ASCII)
_YEARS = re.compile(r"(?:19|20)\d{2} (?:19|20)\d{2}", re.ASCII)
_DATE = re.compile(r"(?:19|20)\d{6}", re.ASCII)


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveOrder:
    """글에 적을 주문 하나. amount는 원으로 셈한 예상 금액이다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """

    name: str
    side: OrderSide
    quantity: Decimal
    amount: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.name, str):
            raise TypeError("name must be str")
        if not isinstance(self.side, OrderSide):
            raise TypeError("side must be OrderSide")
        for value in (self.quantity, self.amount):
            if not isinstance(value, Decimal):
                raise TypeError("quantity and amount must be Decimal")
            if not value.is_finite() or value <= 0:
                raise ValueError("quantity and amount must be positive")


class LiveBundleChange(enum.StrEnum):
    """실전의 묶음 버튼이 한 일.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """

    ENTERED = "entered"
    ROLLED_BACK = "rolled_back"
    TO_CASH = "to_cash"


def account_of_request(request_id: object) -> AccountMode | None:
    """요청 번호가 어느 계좌의 것인지. 꼴이 맞지 않으면 None이고 어느 쪽의 답도 아니다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    if not isinstance(request_id, str):
        return None
    for account, pattern in ((AccountMode.LIVE, _LIVE_REQUEST), (AccountMode.PAPER, _PAPER_REQUEST)):
        found = pattern.fullmatch(request_id)
        if found:
            try:
                date.fromisoformat(found[1])
            except ValueError:
                return None
            return account
    return None


def rollback_button(data: str, account: AccountMode) -> str:
    """되돌리기 버튼의 값(rt:b:<달>:<지문>) 끝에 계좌 한 글자를 붙인다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    if not isinstance(data, str) or not isinstance(account, AccountMode):
        raise TypeError("data must be str and account must be AccountMode")
    found = _ROLLBACK.fullmatch(data)
    if found is None or found[2] is not None:
        raise ValueError("data must be a rollback button without an account")
    return f"{data}:{_LETTERS[account]}"


def read_rollback_button(data: object) -> tuple[str, AccountMode] | None:
    """되돌리기 버튼을 (계좌 글자를 뗀 값, 계좌)로 읽는다. 글자가 없으면 모의의 옛 버튼이다. 꼴이 다르면 None이다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    found = _ROLLBACK.fullmatch(data) if isinstance(data, str) else None
    if found is None:
        return None
    return found[1], AccountMode.LIVE if found[2] == _LETTERS[AccountMode.LIVE] else AccountMode.PAPER


def live_approval(
    day: date,
    expires_at: datetime,
    orders: Sequence[LiveOrder],
    *,
    changed_day: int | None = None,
    warnings: Sequence[str] = (),
) -> str:
    """실전의 주문을 승인받는 글. changed_day는 묶음이나 정책이 바뀐 뒤 몇째 거래일인지다(1~3).

    warnings는 주문 위에 보일 쉬운 글의 목록이다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    require_aware(expires_at, "expires_at")
    if changed_day is not None and (type(changed_day) is not int or not 1 <= changed_day <= _ASK_DAYS):
        raise ValueError(f"changed_day must be 1-{_ASK_DAYS}")
    lines = [f"{LIVE_HEAD} 실제 돈으로 하는 {_day(day)} 주문이에요. 승인할까요?", ""]
    if changed_day is not None:
        lines += [
            f"모델 묶음이나 정책이 바뀐 뒤 {changed_day}번째 거래일이에요. 바뀌면 {_ASK_DAYS}거래일 동안 다시 승인을 받아요.",
            "",
        ]
    lines += _warning_lines(warnings)
    lines += _order_lines(orders)
    lines += [
        "",
        f"답할 수 있는 때: {expires_at.astimezone(_KST):%Y-%m-%d %H:%M}(한국 시각)까지",
        "그때까지 답이 없거나 거절하면 이 날은 실전 주문을 하지 않아요.",
    ]
    return _fits(lines)


def live_trial(day: date, orders: Sequence[LiveOrder], *, warnings: Sequence[str] = ()) -> str:
    """실전 계좌로 셈만 해 본 시험 회차의 목록. 주문은 없다. warnings는 주문 위에 보인다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    return _fits(
        [
            f"{LIVE_TRIAL_HEAD}: 실제 돈의 계좌로 셈만 해 봤어요. 주문은 없어요.",
            "",
            *_warning_lines(warnings),
            f"{_day(day)}에 주문했다면 이랬을 거예요.",
            *_order_lines(orders),
        ]
    )


def live_sell_plan(day: date, orders: Sequence[LiveOrder]) -> str:
    """팔기만 하는 허가의 아침 글. 승인을 묻지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    if any(order.side is not OrderSide.SELL for order in orders):
        raise ValueError("a sell plan must not have a buy order")
    if not orders:
        return (
            f"{LIVE_HEAD} 실제 돈의 계좌에서 {_day(day)}에 팔 것이 없어요. 이 날은 주문하지 않아요.\n"
            "지금 허가는 팔기만 하는 것이라 새로 사지도 않아요."
        )
    return _fits(
        [
            f"{LIVE_HEAD} 실제 돈의 계좌에서 {_day(day)}에 팔 것이에요.",
            "지금 허가는 팔기만 하는 것이라 승인을 묻지 않고 팔아요. 새로 사지 않아요.",
            "",
            *_order_lines(orders),
            "",
            "팔지 않으려면 /halt 를 보내세요. 모의도 함께 멈춰요.",
        ]
    )


def live_not_approved(day: date, *, rejected: bool) -> str:
    """승인을 받지 못해 그날 주문하지 않는다는 글.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    why = "거절해서" if rejected else "기한까지 답이 없어서"
    return f"{LIVE_HEAD} 실제 돈: {why} {_day(day)}에는 주문하지 않아요. 가진 주식은 그대로 있어요."


def halt_answer(*, paper_stopped: bool, live_stopped: bool | None, steps: str = "") -> str:
    """두 계좌를 함께 멈춘 /halt의 답. 멈추지 못한 쪽을 첫 줄에 적고, steps(컴퓨터에서 할 일)를 붙인다.

    live_stopped가 None이면 실전의 정지를 아직 확인하지 못한 것이다. 멈췄다고도 멈추지 못했다고도 하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    # 실전의 None(모름) 말고는, 참이 아닌 것은 모두 멈추지 못한 것이다.
    paper, live = paper_stopped is True, live_stopped is True
    if live_stopped is None:
        mine = f"{PAPER_HEAD}는 멈췄어요." if paper else f"{PAPER_HEAD}는 멈추지 못했어요!"
        return "\n".join(
            [
                f"{LIVE_HEAD} 실제 돈을 멈췄는지 아직 확인하지 못했어요! 주문이 나갈 수 있어요. {mine}",
                "실전의 정지는 계속 해 보고 있고, 켜진 것이 보이면 따로 알려요.",
                *_steps(steps, title="기다리지 말고 컴퓨터에서 바로 할 일:"),
            ]
        )
    if paper and live:
        return (
            f"{LIVE_HEAD} 실제 돈과 {PAPER_HEAD}의 새 주문을 모두 멈췄어요.\n"
            "이미 도는 회차도 다음 주문부터 멈춰요. 이미 낸 주문은 취소하지 않아요."
        )
    if paper:
        first = f"{LIVE_HEAD} 실제 돈을 멈추지 못했어요! 주문이 나갈 수 있어요. {PAPER_HEAD}는 멈췄어요."
    elif live:
        first = f"{PAPER_HEAD}를 멈추지 못했어요! {LIVE_HEAD} 실제 돈은 멈췄어요."
    else:
        first = f"{LIVE_HEAD} 실제 돈도 {PAPER_HEAD}도 멈추지 못했어요! 주문이 나갈 수 있어요."
    return "\n".join([first, *_steps(steps)])


def resume_which_account() -> str:
    """계좌를 적지 않은 /resume의 답. 아무것도 풀지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    return (
        f"{LIVE_HEAD} 실제 돈과 {PAPER_HEAD} 가운데 어느 쪽인지 적지 않아 아무것도 풀지 않았어요.\n"
        "두 계좌의 긴급 정지는 그대로예요. 모의를 풀려면 계좌를 적어 다시 보내세요. 실전은 컴퓨터에서 풀어요."
    )


def auto_off_answer(*, paper_off: bool, live_off: bool, steps: str = "") -> str:
    """계좌를 적지 않은 /auto off의 답. 끄기 요청을 둔 때에 보내므로 꺼졌다고 말하지 않는다.

    paper_off와 live_off의 참은 끄기 요청을 두었다는 뜻이다. 두지 못한 쪽을 첫 줄에 적는다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    paper, live = paper_off is True, live_off is True
    wait = "이미 도는 회차는 끝난 뒤에 꺼져요. 그 전에는 주문이 나갈 수 있으니 지금 막으려면 /halt 를 보내세요."
    if paper and live:
        return (
            f"{LIVE_HEAD} 실제 돈과 {PAPER_HEAD}의 자동 투자를 끄라고 맡겼어요. 30초 안에 꺼져요.\n"
            f"{wait}\n"
            "가진 주식은 그대로 있어요. 실전은 컴퓨터의 명령으로만 다시 켤 수 있어요."
        )
    if paper:
        first = f"{LIVE_HEAD} 실제 돈의 자동 투자를 끄라고 맡기지 못했어요! 주문이 나갈 수 있어요. {PAPER_HEAD}는 맡겼고 30초 안에 꺼져요."
    elif live:
        first = f"{PAPER_HEAD}의 자동 투자를 끄라고 맡기지 못했어요! {LIVE_HEAD} 실제 돈은 맡겼고 30초 안에 꺼져요."
    else:
        first = f"{LIVE_HEAD} 실제 돈도 {PAPER_HEAD}도 자동 투자를 끄라고 맡기지 못했어요! 주문이 나갈 수 있어요."
    return "\n".join([first, *([wait] if paper or live else []), *_steps(steps)])


def live_auto_on_refused() -> str:
    """텔레그램에서 실전을 켜려고 할 때의 답.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    return f"{LIVE_HEAD} 실제 돈의 자동 투자는 텔레그램에서 켤 수 없어요. 바뀐 것은 없어요. 컴퓨터의 명령으로만 켜요."


def live_permit_ending(until: date, days_left: int) -> str:
    """허가가 곧 끝난다는 글. days_left는 오늘 뒤에 남은 거래일 수이고 0이면 오늘이 마지막이다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    if type(days_left) is not int or not 0 <= days_left <= PERMIT_NOTICE_DAYS:
        raise ValueError(f"days_left must be 0-{PERMIT_NOTICE_DAYS}")
    left = f"오늘 뒤로 {days_left}거래일 남았어요" if days_left else "오늘이 마지막 거래일이에요"
    return (
        f"{LIVE_HEAD} 실제 돈으로 주문하는 허가가 {_day(until)}에 끝나요. {left}.\n"
        "저절로 늘어나지 않아요. 끝나면 주문만 멈추고 가진 주식은 그대로 남아요. "
        "그 뒤에는 떨어져도 자동으로 팔지 않아요."
    )


def live_permit_ended(until: date) -> str:
    """허가가 끝났다는 글.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    return (
        f"{LIVE_HEAD} 실제 돈으로 주문하는 허가가 {_day(until)}에 끝났어요. 이제 주문하지 않아요.\n"
        "가진 주식은 그대로 남아 있고, 떨어져도 자동으로 팔지 않아요. 허가는 저절로 늘어나지 않아요."
    )


def live_bundle_answer(change: LiveBundleChange) -> str:
    """실전의 묶음을 넣거나 되돌린 버튼의 답. 버튼은 주문을 켜지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    change = LiveBundleChange(change)
    if change is LiveBundleChange.TO_CASH:
        return (
            f"{LIVE_HEAD} 실제 돈의 모델 묶음을 빼고 현금으로 되돌리게 했어요. 아직 팔지 않았어요.\n"
            "이 버튼은 주문을 켜지 않아요. 승인 없이 모두 팔려면 컴퓨터에서 live leave 를 쳐야 해요."
        )
    did = "계좌에 새 모델 묶음을 넣었어요" if change is LiveBundleChange.ENTERED else "계좌를 앞의 모델 묶음으로 되돌렸어요"
    return (
        f"{LIVE_HEAD} 실제 돈의 {did}.\n"
        f"이 버튼은 주문을 켜지 않아요. 묶음이 바뀌어 적어도 {_ASK_DAYS}거래일 동안 날마다 승인을 다시 받아요."
    )


def live_unsold(day: date, holdings: int) -> str:
    """현금으로 되돌렸는데 팔 수 있는 허가가 없어 아직 팔지 않았다는 글. 날마다 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    if type(holdings) is not int or holdings < 1:
        raise ValueError("holdings must be a positive int")
    return (
        f"{LIVE_HEAD} 실제 돈: {_day(day)}, 아직 팔지 않았어요. {holdings}종목을 그대로 가지고 있어요.\n"
        "팔 수 있는 허가가 없어요. 승인 없이 모두 팔려면 컴퓨터에서 live leave 를 쳐야 해요."
    )


def live_sold_out(day: date) -> str:
    """현금으로 되돌리기가 끝났다는 글.

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    return f"{LIVE_HEAD} 실제 돈: {_day(day)}, 모두 팔았어요. 가진 주식이 없어요."


def live_limit_reached(day: date, limit: str) -> str:
    """한도에 닿았다는 글. limit는 한도의 쉬운 이름이다(예: 하루 손실 한도).

    @doc: knowledge/semantic/design/Connectors.md#87-모의와-실전을-가르는-글과-버튼
    """
    return (
        f"{LIVE_HEAD} 실제 돈: {_day(day)}, 한도에 닿았어요({_name(limit)}).\n"
        "한도는 장중에 떨어지는 것을 그 자리에서 끊지 못해요. 다음 날 더 사지 않게 할 뿐이에요. "
        "가진 주식은 그대로라 더 떨어지면 더 잃을 수 있어요."
    )


def _warning_lines(warnings: Sequence[str]) -> list[str]:
    if isinstance(warnings, str):
        raise TypeError("warnings must be a list of str")
    if not warnings:
        return []
    lines = [_one_line(warning) for warning in warnings]
    if not all(lines):
        raise ValueError("a warning must not be empty")
    return ["먼저 확인하세요.", *(f"- {line}" for line in lines), ""]


def _order_lines(orders: Sequence[LiveOrder]) -> list[str]:
    if not orders:
        return ["살 것도 팔 것도 없어요."]
    lines: list[str] = []
    # 팔 것이 먼저다. 회차도 파는 주문을 먼저 낸다.
    for side, title in ((OrderSide.SELL, "팔 것"), (OrderSide.BUY, "살 것")):
        mine = [order for order in orders if order.side is side]
        if not mine:
            lines.append(f"{title}: 없음")
            continue
        lines.append(f"{title} {len(mine)}건, 모두 약 {_won(sum(order.amount for order in mine))}")
        lines += [f"- {_name(order.name)} {_number(order.quantity)}주, 약 {_won(order.amount)}" for order in mine]
    return lines


def _fits(lines: Sequence[str]) -> str:
    text = "\n".join(lines)
    # 실제 돈의 주문을 몇 개 감추고 승인받지 않는다. 다 적을 수 없으면 글을 만들지 않는다.
    if len(text.encode("utf-16-le")) // 2 > _TEXT_LIMIT:
        raise ValueError(f"the orders and warnings do not fit in {_TEXT_LIMIT} characters")
    return text


def _steps(steps: str, *, title: str = "컴퓨터에서 바로 할 일:") -> list[str]:
    text = _ACCOUNT.sub(_keep_dates, steps).strip()[:_STEPS_LIMIT] if isinstance(steps, str) else ""
    return [title, text or "컴퓨터에서 직접 멈추고 확인하세요."]


def _name(text: str) -> str:
    """한 줄의 짧은 이름."""
    # 가린 뒤에 자른다. 먼저 자르면 잘린 키의 앞부분이 남는다.
    return _one_line(text)[:_NAME_LIMIT] or "이름 모름"


def _one_line(text: str) -> str:
    """비밀을 가린 한 줄. 줄바꿈과 보이지 않는 글자는 빈칸이 된다."""
    visible = "".join(" " if unicodedata.category(letter)[0] in "CZ" else letter for letter in text)
    return _hide(" ".join(visible.split()))


def _hide(text: str) -> str:
    return _SECRETS.sub(_keep_dates, text)


def _keep_dates(found: re.Match[str]) -> str:
    """상품 이름의 만기일(20251231)과 연도 둘(2030 2040)은 남기고 그 밖은 가린다."""
    text = found[0]
    if _YEARS.fullmatch(text):
        return text
    if _DATE.fullmatch(text):
        try:
            datetime.strptime(text, "%Y%m%d")
        except ValueError:
            return "(가림)"
        return text
    return "(가림)"


def _day(day: date) -> str:
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError("day must be date")
    return f"{day.isoformat()}({'월화수목금토일'[day.weekday()]})"


def _won(amount: Decimal) -> str:
    return f"{amount:,.0f}원"


def _number(quantity: Decimal) -> str:
    return f"{quantity.normalize():,f}"
