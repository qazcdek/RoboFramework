"""봇과 매매 서비스의 피드백 판단: 시각, 유효한 요청(2.4), 주문 때 읽는 답(2.5), 봇이 글을 받을지(2.6),
매매 서비스의 다음 할 일(7절). 파일·시계·텔레그램 없이 값만 받아 정한다.

@doc: knowledge/semantic/design/EngineFeedback.md#14-봇과-매매-서비스의-판단
"""

import datetime as dt
import enum
from collections.abc import Collection, Mapping, Sequence, Set
from dataclasses import dataclass

from roboframework.feedback.caps import approved_buys, buy_caps
from roboframework.feedback.change import ChangeError, Interpretation, PlanOrder
from roboframework.feedback.files import FeedbackContext, InboxText, Interpreted, SentMark, require_request_id
from roboframework.feedback.recheck import recheck_interpreted

# 2.1의 시각: 개장에서 뺀 만큼.
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
FEEDBACK_CUTOFF_BEFORE_OPEN = dt.timedelta(minutes=15)
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
REVISION_SEND_LIMIT_BEFORE_OPEN = dt.timedelta(minutes=5)
# 해석이 오지 않을 때 원래 안 확인을 보내는 때: REVISION_SEND_LIMIT의 이만큼 전(7절).
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
NO_SERVICE_BEFORE_SEND_LIMIT = dt.timedelta(minutes=2)
# 주문은 개장 1분 뒤.
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
ORDER_AFTER_OPEN = dt.timedelta(minutes=1)
# 바뀐 안의 시험 회차 시간 한도.
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
REVISION_DRY_RUN_TIMEOUT = dt.timedelta(minutes=3)
# 하루에 보내는 바뀐 안의 수와 LLM을 부르는 수(2.1).
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
FEEDBACK_REVISIONS_LIMIT = 3
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
FEEDBACK_CALLS_LIMIT = 6
# 봇이 받는 글 하나의 길이(글자 수).
# @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
FEEDBACK_TEXT_LIMIT = 500


@dataclass(frozen=True)
class FeedbackSchedule:
    """그날 개장 시각에서 정한 시각들(2.1). 늦게 여는 날도 개장 시각만 주면 맞는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#142-시각
    """

    open_at: dt.datetime

    def __post_init__(self) -> None:
        if not isinstance(self.open_at, dt.datetime) or self.open_at.utcoffset() is None:
            raise ValueError("open_at must be a timezone-aware datetime")

    @property
    def cutoff_at(self) -> dt.datetime:
        """FEEDBACK_CUTOFF: 이때까지 받은 글만 해석한다. 목록의 cutoff_at에 쓴다."""
        return self.open_at - FEEDBACK_CUTOFF_BEFORE_OPEN

    @property
    def revision_send_limit(self) -> dt.datetime:
        """REVISION_SEND_LIMIT: 바뀐 안을 이때까지 보낼 함에 넣지 못하면 넣지 않는다."""
        return self.open_at - REVISION_SEND_LIMIT_BEFORE_OPEN

    @property
    def no_service_at(self) -> dt.datetime:
        """해석이 오지 않으면 원래 안 확인(no_service)을 보내는 때."""
        return self.revision_send_limit - NO_SERVICE_BEFORE_SEND_LIMIT

    @property
    def expires_at(self) -> dt.datetime:
        """모든 버튼 메시지의 만료(개장 시각)."""
        return self.open_at

    @property
    def order_at(self) -> dt.datetime:
        """주문 단계(개장 1분 뒤)."""
        return self.open_at + ORDER_AFTER_OPEN


class DayKind(enum.StrEnum):
    """그날의 종류: 승인하는 날, 목록 날(S65).

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """

    APPROVAL = "approval"
    LIST = "list"


class RequestKind(enum.StrEnum):
    """요청의 종류. 이름의 꼴로 정한다(`trade-<날짜>`, `list-<날짜>`, `-r<n>`, `-c<n>`, `-k<n>`).

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """

    TRADE = "trade"
    LIST = "list"
    REVISION = "revision"
    CONFIRM_ORIGINAL = "confirm_original"
    BOT_CONFIRM = "bot_confirm"


class Answer(enum.StrEnum):
    """버튼의 답.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """

    APPROVED = "approved"
    REJECTED = "rejected"


@dataclass(frozen=True)
class RequestState:
    """그날의 요청 하나와 보냈는지(sent 파일), 답(답 파일).

    sent는 sent 파일의 status("sent"·"not_sent", 없으면 None), sent_at은 sent일 때 보낸 시각이다.
    adjust_sha256은 바뀐 안의 조정 파일 해시다(`-r`은 매매 서비스의 상태 파일에서, `-k`는 봇의 sent 표시에서).
    reasks와 reask_plan은 `-k`가 다시 묻는 요청의 이름과 묻는 안(original·revised)이고, 봇의 sent 표시에서 읽는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """

    request_id: str
    sent: str | None = None
    sent_at: dt.datetime | None = None
    answer: Answer | None = None
    adjust_sha256: str | None = None
    reasks: str | None = None
    reask_plan: str | None = None

    def __post_init__(self) -> None:
        require_request_id(self.request_id)
        if self.reasks is not None:
            require_request_id(self.reasks)
        if self.reask_plan not in (None, "original", "revised"):
            raise ValueError("reask_plan must be None, original or revised")
        if self.sent not in (None, "sent", "not_sent"):
            raise ValueError("sent must be None, sent or not_sent")
        if (self.sent == "sent") != (self.sent_at is not None):
            raise ValueError("sent_at goes with sent only")
        if self.answer is not None and not isinstance(self.answer, Answer):
            raise TypeError("answer must be Answer")

    @property
    def kind(self) -> RequestKind:
        """이름에서 읽은 종류."""
        return request_kind(self.request_id)


def request_kind(request_id: str) -> RequestKind:
    """요청 이름의 종류.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    require_request_id(request_id)
    head, _, rest = request_id.partition("-")
    suffix = rest[10:]
    if not suffix:
        return RequestKind.TRADE if head == "trade" else RequestKind.LIST
    return {"r": RequestKind.REVISION, "c": RequestKind.CONFIRM_ORIGINAL, "k": RequestKind.BOT_CONFIRM}[suffix[1]]


def request_day(request_id: str) -> str:
    """요청 이름의 날짜.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    return require_request_id(request_id).split("-", 1)[1][:10]


def next_request_id(
    base_id: str, letter: str, used_ids: Sequence[str], *, bot_ids: Collection[str] = ()
) -> str:
    """그날 새 버튼 메시지의 이름 `<아침 요청>-<letter><n>`. n은 used_ids와 bot_ids에 있는 같은 글자의 가장 큰
    번호 + 1이다.

    used_ids에는 상태 파일의 requests[]와 sent/에 있는 이름을 모두 넣는다. bot_ids는 텔레그램 연결의 상태 파일
    (`bot_state.json`)의 확인 요청 이름이다. 그 파일에 있는 이름을 다시 보내면 연결이 ValueError를 내므로, sent
    표시를 쓰기 전에 봇이 죽어 sent/에 없는 이름도 피한다. 날짜가 다르거나 요청 이름이 아닌 것은 건너뛴다.
    한 번 쓴 번호는 보내지 못했어도 다시 쓰지 않는다(14.7). 999를 넘으면 ValueError다.

    @doc: knowledge/semantic/design/EngineFeedback.md#147-서비스가-부르는-차례
    """
    if request_kind(base_id) not in (RequestKind.TRADE, RequestKind.LIST):
        raise ValueError("base_id must be a morning request")
    if letter not in ("r", "c", "k"):
        raise ValueError("letter must be r, c or k")
    prefix = f"{base_id}-{letter}"
    used = [int(require_request_id(x)[len(prefix):]) for x in used_ids if x.startswith(prefix)]
    used += [int(x[len(prefix):]) for x in bot_ids if x.startswith(prefix) and _is_request_id(x)]
    number = max(used, default=0) + 1
    return require_request_id(f"{prefix}{number}")


def _is_request_id(value: str) -> bool:
    try:
        require_request_id(value)
    except ValueError:
        return False
    return True


def base_request_id(day_kind: DayKind, day: str) -> str:
    """그날 아침 메시지의 요청 이름: 승인하는 날은 `trade-<날짜>`, 목록 날은 `list-<날짜>`.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    return require_request_id(f"{'trade' if DayKind(day_kind) is DayKind.APPROVAL else 'list'}-{day}")


def valid_request(requests: Sequence[RequestState], base_id: str) -> RequestState | None:
    """유효한 요청(2.4): 아침 요청 뒤에 보낸(sent) 버튼 메시지 가운데 가장 늦게 보낸 것, 없으면 아침 요청.

    봇은 버튼 메시지를 보낼 때마다 그날 살아 있는 요청을 모두 닫으므로 가장 늦게 보낸 것만 살아 있다.
    아침 요청이 없거나 둘이거나, 보낸 시각이 같은 둘이 있거나, 이름이 겹치거나, 날짜가 다른 요청이 섞여 있으면
    None(확실하지 않음)이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    ids = [r.request_id for r in requests]
    if len(set(ids)) != len(ids) or ids.count(base_id) != 1:
        return None
    if any(request_day(request_id) != request_day(base_id) for request_id in ids):
        return None
    base = next(r for r in requests if r.request_id == base_id)
    if any(r.kind in (RequestKind.TRADE, RequestKind.LIST) and r.request_id != base_id for r in requests):
        return None
    sent = [r for r in requests if r.request_id != base_id and r.sent == "sent"]
    if not sent:
        return base
    latest = max(r.sent_at for r in sent if r.sent_at is not None)
    tops = [r for r in sent if r.sent_at == latest]
    return tops[0] if len(tops) == 1 else None


class Plan(enum.StrEnum):
    """주문할 안.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """

    ORIGINAL = "original"
    REVISED = "revised"
    NONE = "none"


@dataclass(frozen=True)
class DayState:
    """주문 단계에서 보는 그날의 상태.

    requests의 하나는 아침 요청(base)이다. unreadable은 상태 파일, held, sent, 답 파일 가운데 읽지 못한 것이
    있는지다. held는 글을 보낸 날인지, skipped는 쉬기로 했는지(3.4)다.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """

    day: str
    day_kind: DayKind
    requests: tuple[RequestState, ...]
    held: bool = False
    skipped: bool = False
    unreadable: bool = False


@dataclass(frozen=True)
class OrderDecision:
    """주문 단계의 판단. counts_as_approved는 승인하는 날에 승인한 날로 세는지(목록 날은 None).

    reason은 알릴 까닭이다(ORDER_REASONS).

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """

    plan: Plan
    reason: str
    request_id: str | None = None
    adjust_sha256: str | None = None
    counts_as_approved: bool | None = None


# 주문 판단의 까닭.
# @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
ORDER_REASONS = (
    "unreadable",
    "uncertain_requests",
    "stray_answer",
    "skipped",
    "approved_revision",
    "approved_original",
    "rejected",
    "held_no_answer",
    "no_answer",
    "list_as_is",
    "list_not_sent",
)


def decide_order(state: DayState) -> OrderDecision:
    """2.5의 표를 위에서부터 보고 처음 맞는 줄을 따른다. 확실하지 않은 상태는 모두 주문하지 않음이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#143-유효한-요청과-주문-때-읽는-답
    """
    approval = DayKind(state.day_kind) is DayKind.APPROVAL

    def none(reason: str) -> OrderDecision:
        return OrderDecision(Plan.NONE, reason, counts_as_approved=False if approval else None)

    if state.unreadable:
        return none("unreadable")
    base_id = base_request_id(state.day_kind, state.day)
    valid = valid_request(state.requests, base_id)
    if valid is None:
        return none("uncertain_requests")
    # 유효한 요청이 아닌 곳의 답(대체된 요청의 답, 옛 봇)이나 버튼 없는 목록의 답은 확실하지 않다.
    if any(r.answer is not None and r is not valid for r in state.requests) or (
        valid.kind is RequestKind.LIST and valid.answer is not None
    ):
        return none("stray_answer")
    if state.skipped:
        return none("skipped")
    counted = True if approval else None
    if valid.adjust_sha256 and valid.kind not in (RequestKind.REVISION, RequestKind.BOT_CONFIRM):
        # 조정 해시는 바뀐 안과 그것을 다시 묻는 -k에만 있다.
        return none("uncertain_requests")
    if valid.answer is Answer.APPROVED:
        if valid.kind is RequestKind.BOT_CONFIRM:
            plan = _reasked_plan(valid, state.requests)
            if plan is None:
                return none("uncertain_requests")
            if plan is Plan.REVISED:
                return OrderDecision(Plan.REVISED, "approved_revision", valid.request_id, valid.adjust_sha256, counted)
            return OrderDecision(Plan.ORIGINAL, "approved_original", valid.request_id, None, counted)
        if valid.kind is RequestKind.REVISION:
            if not valid.adjust_sha256:
                return none("uncertain_requests")
            return OrderDecision(Plan.REVISED, "approved_revision", valid.request_id, valid.adjust_sha256, counted)
        return OrderDecision(Plan.ORIGINAL, "approved_original", valid.request_id, None, counted)
    if valid.answer is Answer.REJECTED:
        return none("rejected")
    if state.held or valid.request_id != base_id:
        # 글을 보낸 날이다. 버튼 메시지를 보냈으면 held를 읽지 못했어도 그날은 글을 보낸 날로 본다.
        return none("held_no_answer")
    if approval:
        return none("no_answer")
    base = next(r for r in state.requests if r.request_id == base_id)
    return OrderDecision(Plan.ORIGINAL, "list_as_is" if base.sent == "sent" else "list_not_sent", base_id)


def _reasked_plan(confirm: RequestState, requests: Sequence[RequestState]) -> Plan | None:
    """`-k`의 승인이 어느 안의 승인인지. 분명하지 않으면 None(주문하지 않음).

    sent 표시에 다시 묻는 요청과 묻는 안이 있고, 그 요청이 그날의 요청들에 있어야 한다. revised면 그 요청이
    `-r`이고 해시가 그 `-r`의 것과 같아야 한다. original이면 그 요청이 `trade-<날짜>`나 `-c`이고 해시가 없어야 한다.
    """
    target = next((r for r in requests if r.request_id == confirm.reasks), None)
    if confirm.reasks is None or confirm.reask_plan is None or target is None:
        return None
    if confirm.reask_plan == "revised":
        if (target.kind is RequestKind.REVISION and target.adjust_sha256 and confirm.adjust_sha256
                and target.adjust_sha256 == confirm.adjust_sha256):
            return Plan.REVISED
        return None
    if target.kind in (RequestKind.TRADE, RequestKind.CONFIRM_ORIGINAL) and confirm.adjust_sha256 is None:
        return Plan.ORIGINAL
    return None


def reask_fields(pressed: RequestState) -> tuple[str, str, str | None]:
    """봇이 `-k`의 sent 표시에 적을 (reasks, plan, adjust_sha256). 누른 요청이 `-r`이면 그 해시로 revised,
    `trade-<날짜>`나 `-c`면 original이다. 해시가 없는 `-r`이나 그 밖의 요청은 ValueError(다시 묻지 않는다).

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    if pressed.kind is RequestKind.REVISION:
        if not pressed.adjust_sha256:
            raise ValueError("a -r request without adjust_sha256 cannot be re-asked")
        return pressed.request_id, "revised", pressed.adjust_sha256
    if pressed.kind in (RequestKind.TRADE, RequestKind.CONFIRM_ORIGINAL):
        return pressed.request_id, "original", None
    raise ValueError("only trade, -r and -c are re-asked")


# ---- 봇이 글을 받을지(2.6)

# 바꿀 수 없다는 답 끝에 붙이는 막는 길.
# @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
BLOCK_PATH = "지금 모든 주문을 막으려면 /halt, 내일부터 자동 투자를 멈추려면 /auto off(다시 켤 때까지 이어져요)."
# 2.6의 차례마다 봇의 답.
# @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
BOT_REPLIES = {
    "approved": f"이미 승인해서 오늘 주문은 바꿀 수 없어요. {BLOCK_PATH}",
    "no_order": "오늘은 주문하지 않기로 해서 바꿀 것이 없어요.",
    "closed": f"오늘 주문을 이미 시작해서 바꿀 수 없어요. {BLOCK_PATH}",
    "no_morning": f"지금 바꿀 오늘 주문이 없어요. {BLOCK_PATH}",
    "cutoff": (
        "개장이 가까워 글로는 바꿀 수 없어요. 오늘은 버튼으로 고른 안만 주문해요. "
        f"버튼을 누르지 않으면 오늘은 주문하지 않아요. {BLOCK_PATH}"
    ),
    "limit": f"오늘은 더 바꿀 수 없어요. 지금 안에 버튼으로 답해 주세요. {BLOCK_PATH}",
    "limit_list": (
        "오늘은 더 바꿀 수 없어요. 오늘은 버튼으로 고른 안만 주문해요. "
        f"버튼을 누르지 않으면 오늘은 주문하지 않아요. {BLOCK_PATH}"
    ),
    "unreadable": (
        "지금 오늘 주문의 상태를 읽지 못해 글을 반영할 수 없어요. 오늘은 버튼으로 고른 안만 주문해요. "
        f"버튼을 누르지 않으면 오늘은 주문하지 않아요. {BLOCK_PATH}"
    ),
    "too_long": "글이 길어(500자 넘음) 읽지 않았어요. 짧게 다시 보내 주세요. 오늘은 버튼으로 고른 안만 주문해요.",
    "accepted": (
        "피드백을 받았어요. 바꾼 안을 만들고 있어요. 오늘은 버튼으로 고른 안만 주문해요. "
        "버튼을 누르지 않으면 오늘은 주문하지 않아요. 짧은 인사도 글로 봐요. "
        "받았다는 답이 없으면 전달되지 않은 것이에요."
    ),
    "overlap": (
        "주문 단계와 겹쳤어요. 이 글이 오늘 주문에 반영되었는지는 곧 오는 결과 알림으로 보세요. "
        f"{BLOCK_PATH}"
    ),
}


@dataclass(frozen=True)
class BotTextState:
    """봇이 글 하나를 받을 때 보는 것.

    registered는 등록된 사용자의 1:1 대화이고 전달한 글이 아닌지(8.1)다. day_kind는 그날의 종류(답의 글이
    다르다), unreadable은 상태 파일·sent·답 파일·쉬기·closed 가운데 읽지 못한 것이 있는지다.
    valid_answer는 유효한 요청의 답, cutoff_at은 목록의 cutoff_at(목록이 없거나 읽지 못하면 None),
    calls_used는 그날 LLM을 부른 수(읽지 못하면 None, 다 쓴 것으로 본다)다.

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """

    registered: bool
    now: dt.datetime
    morning_sent: bool
    day_kind: DayKind
    unreadable: bool = False
    valid_answer: Answer | None = None
    skipped: bool = False
    closed: bool = False
    cutoff_at: dt.datetime | None = None
    revisions_sent: int = 0
    calls_used: int | None = 0
    text_length: int = 0


@dataclass(frozen=True)
class BotTextDecision:
    """봇의 판단: 받는지(inbox에 씀), held를 쓰는지, 답의 종류(BOT_REPLIES의 키, 답하지 않으면 None).

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """

    accept: bool
    write_held: bool
    reply: str | None
    row: int

    @property
    def reply_text(self) -> str | None:
        """보낼 답의 글."""
        return None if self.reply is None else BOT_REPLIES[self.reply]

    @property
    def held_reason(self) -> str | None:
        """held 파일에 적을 까닭(files.HELD_REASONS의 하나). held를 쓰지 않으면 None."""
        if not self.write_held:
            return None
        return {"accepted": "text", "cutoff": "cutoff", "too_long": "too_long", "limit": "limit",
                "limit_list": "limit", "unreadable": "unreadable"}[self.reply or ""]


def decide_text(state: BotTextState) -> BotTextDecision:
    """2.6의 차례대로 본다. 답이 있는지를 시각보다 먼저 본다.

    아침 메시지를 보낸 날에 답도 closed도 없으면 글을 받지 못해도 늘 held를 쓴다(차례 7·8·9). 그래야
    목록 날에 "사지 마"를 보냈는데 목록이나 부른 수를 읽지 못해 그대로 주문하는 일이 없다. 상태를 읽지
    못해 차례 3~5를 가릴 수 없을 때도 held를 쓴다(차례 2). held는 주문을 줄이기만 한다.

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    if not state.registered:
        return BotTextDecision(False, False, None, 1)
    if state.unreadable:
        return BotTextDecision(False, True, "unreadable", 2)
    if state.valid_answer is Answer.APPROVED:
        return BotTextDecision(False, False, "approved", 3)
    if state.valid_answer is Answer.REJECTED or state.skipped:
        return BotTextDecision(False, False, "no_order", 4)
    if state.closed:
        return BotTextDecision(False, False, "closed", 5)
    if not state.morning_sent:
        return BotTextDecision(False, False, "no_morning", 6)
    if state.cutoff_at is not None and state.now >= state.cutoff_at:
        return BotTextDecision(False, True, "cutoff", 7)
    if (
        state.cutoff_at is None
        or state.revisions_sent >= FEEDBACK_REVISIONS_LIMIT
        or state.calls_used is None
        or state.calls_used >= FEEDBACK_CALLS_LIMIT
    ):
        limit = "limit" if DayKind(state.day_kind) is DayKind.APPROVAL else "limit_list"
        return BotTextDecision(False, True, limit, 8)
    if state.text_length > FEEDBACK_TEXT_LIMIT:
        return BotTextDecision(False, True, "too_long", 9)
    return BotTextDecision(True, True, "accepted", 10)


class ButtonAction(enum.StrEnum):
    """버튼을 눌렀을 때 봇이 할 일(2.4, 2.6).

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """

    WRITE_ANSWER = "write_answer"
    SEND_BOT_CONFIRM = "send_bot_confirm"
    SUPERSEDED = "superseded"
    UNREADABLE = "unreadable"


# 상태를 읽지 못해 승인 버튼을 받지 못했을 때의 답(14.4). 텔레그램 연결의 상태 파일에는 이미 답이 남아 그 버튼을
# 다시 누를 수 없으므로, 받지 못했다는 것과 막는 길을 알린다.
# @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
BUTTON_UNREADABLE_REPLY = (
    "지금 오늘 주문의 상태를 읽지 못해 이 승인을 받지 못했어요. 이 승인으로는 주문하지 않아요. " + BLOCK_PATH
)


def decide_button(
    *, request_id: str, valid_id: str | None, answer: Answer, processing: bool, unreadable: bool = False
) -> ButtonAction:
    """유효한 요청이 아닌 버튼은 SUPERSEDED(답 파일을 쓰지 않고 "다른 안으로 바뀌었어요")다.

    `trade-<날짜>`, 바뀐 안 `-r<n>`, 원래 안 확인 `-c<n>`의 승인은 받은 글을 아직 처리 중이면(inbox에 있고
    done이 없음) 답 파일 대신 `-k<n>` 확인을 보낸다. `-r`을 다시 묻는 `-k`는 그 `-r`의 조정 해시를 갖고,
    그 승인은 그 바뀐 안의 승인이다. `-k`의 승인과 거절은 언제나 바로 쓴다. processing은 texts_processing으로 정한다.

    unreadable(상태 파일, sent/, 답 파일, inbox·done 가운데 하나를 읽지 못해 유효한 요청이나 처리 중인지를 모름)이면
    승인은 UNREADABLE(답 파일을 쓰지 않고 BUTTON_UNREADABLE_REPLY로 답함)이고, 거절은 WRITE_ANSWER다. 거절은
    주문을 줄이기만 하고, 유효한 요청이 아닌 곳의 답 파일은 주문 때 읽지 않는다(2.4).

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    if unreadable:
        return ButtonAction.WRITE_ANSWER if answer is Answer.REJECTED else ButtonAction.UNREADABLE
    if valid_id is None or request_id != valid_id:
        return ButtonAction.SUPERSEDED
    if answer is Answer.APPROVED and processing and request_kind(request_id) in _REASKED:
        return ButtonAction.SEND_BOT_CONFIRM
    return ButtonAction.WRITE_ANSWER


_REASKED = (RequestKind.TRADE, RequestKind.REVISION, RequestKind.CONFIRM_ORIGINAL)


def texts_processing(
    *,
    inbox_ids: Set[int],
    handled_ids: Set[int],
    text_requests: Collection[str],
    sent: Mapping[str, SentMark],
) -> bool:
    """받은 글을 아직 처리 중인지(decide_button의 processing, 2.6).

    done이 다루지 않은 받은 글(inbox_ids - handled_ids)이 있거나, 글의 결과로 매매 서비스가 만든 `-r`·`-c`
    (text_requests: 상태 파일의 requests[]에서 `queued`·`put`인 것) 가운데 아직 보내지 않았거나(sent 표시가 없음)
    보내지 못한(`send_failed`) 것이 있으면 처리 중이다. REVISION_SEND_LIMIT 뒤에도 같다(그 `-r`·`-c`는 더 보내지
    않지만, 앞선 안의 승인은 글을 반영하지 않은 안이므로 다시 묻는다).

    @doc: knowledge/semantic/design/EngineFeedback.md#144-봇이-글을-받을지
    """
    if inbox_ids - handled_ids:
        return True
    for request_id in text_requests:
        if request_kind(request_id) not in (RequestKind.REVISION, RequestKind.CONFIRM_ORIGINAL):
            raise ValueError("text_requests must be -r or -c requests")
        mark = sent.get(request_id)
        if mark is None or (mark.status == "not_sent" and mark.reason == "send_failed"):
            return True
    return False


def recover_sent(
    *, day: str, bot_messages: Mapping[str, int], sent: Mapping[str, SentMark], now: dt.datetime
) -> tuple[SentMark, ...]:
    """봇이 메시지를 보낸 뒤 sent 표시를 쓰기 전에 죽었을 때, 다시 켜서 쓸 sent 표시(14.7).

    bot_messages는 텔레그램 연결의 상태 파일(`bot_state.json`)에 남은 확인 요청 이름과 메시지 번호다. 그날의 요청
    이름인데 sent 표시가 없는 것마다 하나씩 낸다. `-k`가 아니면 보낸 시각을 now로 한 `sent`(남은 메시지 번호),
    `-k`면 무엇을 다시 묻는지 알 수 없으므로 `not_sent`(`unrecorded`)다. 그 `-k`의 버튼은 유효한 요청이 아니게
    되어 주문하지 않는 쪽이다. now는 다시 켠 뒤 아무것도 보내기 전의 시각이어야 한다. 그래야 메운 요청이 그때까지
    가장 늦게 보낸 것이 된다. 시계가 뒤로 가 now가 이미 있는 표시보다 이르면 그 가장 늦은 시각의 1초 뒤로 쓴다
    (옛 요청이 유효해지지 않게). 날짜가 다르거나 요청 이름이 아닌 것은 건너뛴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#147-서비스가-부르는-차례
    """
    marks = []
    times = [mark.sent_at for mark in sent.values() if mark.sent_at is not None]
    sent_at = max([now, *(time + dt.timedelta(seconds=1) for time in times)])
    for request_id, message_id in sorted(bot_messages.items()):
        if not _is_request_id(request_id) or request_day(request_id) != day or request_id in sent:
            continue
        if request_kind(request_id) is RequestKind.BOT_CONFIRM:
            marks.append(SentMark(request_id, "not_sent", reason="unrecorded"))
        else:
            marks.append(SentMark(request_id, "sent", sent_at=sent_at, message_id=message_id))
    return tuple(marks)


# ---- 매매 서비스의 다음 할 일(2.3의 4, 7절)


class ResultCheck(enum.StrEnum):
    """해석 결과를 다시 검사하고 상한으로 셈한 것.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """

    FAILED = "failed"
    INVALID = "invalid"
    UNCHANGED = "unchanged"
    CHANGED = "changed"
    SKIP = "skip"
    ASK_SKIP = "ask_skip"


@dataclass(frozen=True)
class CheckedResult:
    """다시 검사한 결과: 종류, 검사를 지난 해석(INVALID·FAILED면 None), 줄어든 매수의 상한(CHANGED만).

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """

    check: ResultCheck
    interpretation: Interpretation | None = None
    caps: Mapping[str, int] | None = None


def check_result(
    item: Interpreted,
    *,
    context: FeedbackContext,
    texts: Sequence[InboxText],
    preview: Mapping[str, object],
    orders: Sequence[PlanOrder] | None = None,
) -> CheckedResult:
    """해석 결과를 recheck_interpreted로 다시 보고, 원래 미리 보기로 상한을 셈해 종류를 정한다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    if item.status != "ok":
        return CheckedResult(ResultCheck.FAILED)
    try:
        interpretation = recheck_interpreted(item, context=context, texts=texts)
        if interpretation.skip_day:
            check = ResultCheck.ASK_SKIP if interpretation.ask_before_skip else ResultCheck.SKIP
            return CheckedResult(check, interpretation)
        caps = buy_caps(interpretation, tuple(orders or context.orders), approved_buys(preview))
    except (ChangeError, ValueError, TypeError, KeyError):
        return CheckedResult(ResultCheck.INVALID)
    if not caps:
        return CheckedResult(ResultCheck.UNCHANGED, interpretation)
    return CheckedResult(ResultCheck.CHANGED, interpretation, dict(caps))


class NextAction(enum.StrEnum):
    """매매 서비스가 이 tick에 할 일.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """

    NOTHING = "nothing"
    WAIT = "wait"
    START_DRY_RUN = "start_dry_run"
    CONFIRM_ORIGINAL = "confirm_original"
    SKIP_DAY = "skip_day"
    NOTIFY_TOO_LATE = "notify_too_late"


@dataclass(frozen=True)
class FeedbackTick:
    """매매 서비스가 tick마다 보는 것.

    results는 done이 없는 그날의 해석 결과, inbox_ids는 그날 받은 글의 update_id, handled_ids는 done이 있는
    결과들의 update_id다. latest_check는 pending_result(results)를 check_result로 본 것이다.
    buttons_queued는 그날 글 뒤에 보낼 함에 넣은 버튼 메시지(바뀐 안, 원래 안 확인)의 수,
    not_read_sent와 no_service_sent는 해석 없이 원래 안 확인을 그 까닭으로 넣었는지,
    inbox_over_limit은 scan_inbox가 그날 글이 INBOX_MAX_FILES를 넘었다고 본 것이다.
    answered는 그때 유효한 요청에 온 답(`approved`, `rejected`, 없으면 None)이다(너무 늦은 알림의 글을 고른다).

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """

    now: dt.datetime
    schedule: FeedbackSchedule
    held: bool
    results: tuple[Interpreted, ...] = ()
    inbox_ids: frozenset[int] = frozenset()
    handled_ids: frozenset[int] = frozenset()
    latest_check: CheckedResult | None = None
    revisions_sent: int = 0
    buttons_queued: int = 0
    not_read_sent: bool = False
    no_service_sent: bool = False
    too_late_notified: bool = False
    dry_run_running: bool = False
    closed: bool = False
    skipped: bool = False
    inbox_over_limit: bool = False
    answered: str | None = None

    def __post_init__(self) -> None:
        if self.answered not in (None, "approved", "rejected"):
            raise ValueError("answered must be approved, rejected or None")


@dataclass(frozen=True)
class TickDecision:
    """다음 할 일. seq는 다룰 결과, discard는 done(discarded)으로 적을 더 앞의 결과들이다.

    reason은 원래 안 확인의 까닭(message.FAILURE_TEXT의 키, 바꾼 것이 없으면 None)이거나, notify_too_late이면
    이미 온 답(too_late_approved, too_late_rejected)이나 글 뒤에 넣은 버튼이 있는지(too_late_buttons, too_late),
    skip_asked는 가려진 글의 쉬기를 묻는지, dry_run_timeout은 시험 회차의 시간 한도다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """

    action: NextAction
    seq: int | None = None
    discard: tuple[int, ...] = ()
    reason: str | None = None
    skip_asked: bool = False
    dry_run_timeout: dt.timedelta | None = None


def pending_result(results: Sequence[Interpreted]) -> Interpreted | None:
    """done이 없는 결과 가운데 가장 늦은 차례. 더 앞의 것은 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    return max(results, key=lambda item: item.seq, default=None)


def next_action(tick: FeedbackTick) -> TickDecision:
    """매매 서비스가 이 tick에 할 일 하나를 정한다(2.1의 시각, 7절, 9.1의 F6).

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    if tick.closed or tick.skipped or not tick.held:
        return TickDecision(NextAction.NOTHING)
    if tick.dry_run_running:
        return TickDecision(NextAction.WAIT)
    latest = pending_result(tick.results)
    discard = tuple(sorted(item.seq for item in tick.results if latest is not None and item.seq < latest.seq))
    schedule = tick.schedule
    if tick.now >= schedule.revision_send_limit:
        # 반영하지 못한 글이 있으면(다루지 못한 결과, no_service로 알리지 않은 채 해석을 기다리는 글, 아무 버튼도
        # 넣지 못함) 한 번 알린다. 앞의 버튼이 있어도 알린다. 결과의 done은 쓰지 않는다.
        waiting = bool(tick.inbox_ids - tick.handled_ids) and not tick.no_service_sent
        unreflected = latest is not None or waiting or (
            tick.buttons_queued == 0 and not tick.not_read_sent and not tick.no_service_sent)
        if unreflected and not tick.too_late_notified:
            if tick.answered is not None:
                return TickDecision(NextAction.NOTIFY_TOO_LATE, reason=f"too_late_{tick.answered}")
            has_button = tick.buttons_queued > 0 or tick.not_read_sent or tick.no_service_sent
            return TickDecision(NextAction.NOTIFY_TOO_LATE, reason="too_late_buttons" if has_button else "too_late")
        return TickDecision(NextAction.NOTHING)
    if tick.inbox_over_limit and latest is not None:
        # 그날 글이 너무 많으면 결과가 ok여도 쓰지 않는다(읽지 않은 글이 있다).
        return TickDecision(NextAction.CONFIRM_ORIGINAL, latest.seq, discard, reason="too_many")
    pending_ids = tick.inbox_ids - tick.handled_ids
    if latest is not None and not tick.inbox_over_limit and tick.inbox_ids <= set(latest.update_ids):
        return _for_result(tick, latest, discard)
    if pending_ids or tick.inbox_over_limit:
        # 그날 글 전체를 담은 결과를 기다린다(해석 뒤 새 글이 오면 그 결과는 다시 검사하지 않고 기다림).
        # 한도의 시각까지 오지 않으면 no_service로 원래 안 확인을 보낸다. not_read 확인을 보낸 뒤에 온 글도
        # 같다(no_service는 하루 한 번).
        if tick.now >= schedule.no_service_at and not tick.no_service_sent:
            return TickDecision(NextAction.CONFIRM_ORIGINAL, discard=discard, reason="no_service")
        return TickDecision(NextAction.WAIT, discard=discard)
    if tick.buttons_queued == 0 and not tick.not_read_sent and not tick.no_service_sent:
        # 글을 보낸 날인데 읽을 글이 없다(2.6의 차례 2·7·8·9: 상태를 읽지 못함, 바꿀 시각이 지남, 더 바꿀 수
        # 없음, 너무 긴 글).
        return TickDecision(NextAction.CONFIRM_ORIGINAL, discard=discard, reason="not_read")
    return TickDecision(NextAction.NOTHING, discard=discard)


def _for_result(tick: FeedbackTick, latest: Interpreted, discard: tuple[int, ...]) -> TickDecision:
    checked = tick.latest_check
    if latest.status != "ok":
        return TickDecision(NextAction.CONFIRM_ORIGINAL, latest.seq, discard, reason=latest.kind)
    if checked is None:
        raise ValueError("latest_check is needed for an ok result")
    if checked.check is ResultCheck.CHANGED:
        if tick.revisions_sent >= FEEDBACK_REVISIONS_LIMIT:
            return TickDecision(NextAction.CONFIRM_ORIGINAL, latest.seq, discard, reason="revision_limit")
        timeout = min(REVISION_DRY_RUN_TIMEOUT, tick.schedule.revision_send_limit - tick.now)
        return TickDecision(NextAction.START_DRY_RUN, latest.seq, discard, dry_run_timeout=timeout)
    if checked.check is ResultCheck.SKIP:
        return TickDecision(NextAction.SKIP_DAY, latest.seq, discard)
    if checked.check is ResultCheck.ASK_SKIP:
        return TickDecision(NextAction.CONFIRM_ORIGINAL, latest.seq, discard, skip_asked=True)
    if checked.check is ResultCheck.UNCHANGED:
        return TickDecision(NextAction.CONFIRM_ORIGINAL, latest.seq, discard)
    return TickDecision(NextAction.CONFIRM_ORIGINAL, latest.seq, discard, reason="recheck_failed")


class DryRunOutcome(enum.StrEnum):
    """바뀐 안의 시험 회차가 끝난 뒤 할 일.

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """

    QUEUE_REVISION = "queue_revision"
    CONFIRM_ORIGINAL = "confirm_original"
    END_DAY_AUTO_OFF = "end_day_auto_off"
    TOO_LATE = "too_late"
    DISCARD_NEW_TEXT = "discard_new_text"


def after_dry_run(
    *,
    exit_code: int | None,
    timed_out: bool,
    preview_ok: bool,
    now: dt.datetime,
    schedule: FeedbackSchedule,
    new_text: bool,
) -> DryRunOutcome:
    """시험 회차의 끝: `0`·`3`이고 미리 보기를 읽었으면 바뀐 안을 넣고, `4`이면 그날을 끝내며(13.10),
    그 밖·시간 초과·미리 보기를 읽지 못함은 원래 안 확인(dry_run_failed)이다.
    REVISION_SEND_LIMIT가 지났으면 아무것도 넣지 않고 done도 쓰지 않는다(TOO_LATE, next_action이 한 번 알린다). 시험 회차 중에 그 결과가 담지 않은
    새 글이 왔으면(new_text) 그 안을 버리고(DISCARD_NEW_TEXT, done은 discarded) 모든 글의 해석을 기다린다(8.2).

    @doc: knowledge/semantic/design/EngineFeedback.md#145-매매-서비스의-다음-할-일
    """
    if exit_code == 4 and not timed_out:
        return DryRunOutcome.END_DAY_AUTO_OFF
    if now >= schedule.revision_send_limit:
        return DryRunOutcome.TOO_LATE
    if new_text:
        return DryRunOutcome.DISCARD_NEW_TEXT
    if not timed_out and exit_code in (0, 3) and preview_ok:
        return DryRunOutcome.QUEUE_REVISION
    return DryRunOutcome.CONFIRM_ORIGINAL
