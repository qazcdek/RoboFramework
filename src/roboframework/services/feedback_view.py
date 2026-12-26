"""그날의 피드백 요청과 답을 모은다(봇과 매매 서비스가 함께 씀, EngineFeedback.md 14.7의 "요청 모으기").

매매 서비스의 상태 파일(`requests[]`), 봇의 `sent/` 표시, 답 파일을 읽어 요청마다 `RequestState`를 만들고 유효한
요청을 정한다. 하나라도 읽지 못하면 `unreadable`이다. 판단은 roboframework.feedback.decide의 함수가 한다.

@doc: knowledge/semantic/design/Deploy.md#1463-글
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from roboframework.feedback import files as feedback_files
from roboframework.feedback.decide import (
    Answer,
    DayKind,
    RequestKind,
    RequestState,
    request_kind,
    valid_request,
)
from roboframework.feedback.files import FeedbackFileError, FeedbackPaths, SentMark
from roboframework.services.telegram_folder import AnswerFileError, StoredAnswer, TelegramFolder

# 쉬기로 한 날의 order.detail(EngineFeedback.md 3.4).
SKIP_DETAIL = "feedback_skip"


@dataclass
class DayView:
    """그날의 요청들, 유효한 요청, 읽지 못했는지, 쉬기, `closed`, 처리 중인 `-r`·`-c`, `sent` 표시.

    `base_id`는 보낸 표시가 있는 아침 요청이다(없으면 아침 메시지를 보내지 않은 날).

    @doc: knowledge/semantic/design/Deploy.md#1463-글
    """

    day: str
    day_kind: DayKind
    base_id: str | None
    requests: tuple[RequestState, ...] = ()
    valid: RequestState | None = None
    unreadable: bool = False
    skipped: bool = False
    closed: bool = False
    text_requests: tuple[str, ...] = ()
    marks: Mapping[str, SentMark] = field(default_factory=dict)

    @property
    def morning_sent(self) -> bool:
        """아침 메시지를 보냈는지."""
        return self.base_id is not None

    def state_of(self, request_id: str) -> RequestState | None:
        """그 요청의 RequestState. 없으면 None이다."""
        return next((r for r in self.requests if r.request_id == request_id), None)


def answer_of(stored: StoredAnswer | None) -> Answer | None:
    """답 파일의 답. 만료 뒤의 답(`expired: true`)은 `approved`여도 답이 없는 것이다(끈 판의 승인 읽기와 같다).

    @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
    """
    if stored is None or stored.expired:
        return None
    return Answer(stored.decision)


def read_day_view(paths: FeedbackPaths, folder: TelegramFolder, trading_dir: Path, day: str) -> DayView:
    """그날의 요청과 답을 모은다. 상태 파일, `sent/`, 답 파일, `closed` 가운데 읽지 못한 것이 있으면 `unreadable`.

    @doc: knowledge/semantic/design/Deploy.md#1463-글
    """
    from roboframework.services.trading import TradingDays, TradingStateError

    unreadable = False
    day_kind = DayKind.APPROVAL
    skipped = False
    state_requests: list[dict[str, Any]] = []
    try:
        state = TradingDays(trading_dir).read(date.fromisoformat(day))
        day_kind = DayKind.APPROVAL if state.needs_approval else DayKind.LIST
        skipped = (state.order or {}).get("detail") == SKIP_DETAIL
        state_requests = [dict(item) for item in state.requests]
    except (TradingStateError, ValueError, OSError):
        unreadable = True
    try:
        scan = feedback_files.scan_sent(paths, day)
        marks = dict(scan.marks)
        unreadable = unreadable or not scan.readable
    except FeedbackFileError:
        marks, unreadable = {}, True
    hashes = {r["request_id"]: r.get("adjust_sha256") for r in state_requests}
    requests = []
    for request_id in sorted({*hashes, *marks}):
        mark = marks.get(request_id)
        try:
            stored = folder.read_answer_checked(request_id)
        except (AnswerFileError, ValueError):
            stored, unreadable = None, True
        sha = hashes.get(request_id) if request_kind(request_id) is RequestKind.REVISION else None
        if mark is not None and mark.adjust_sha256 is not None:
            sha = mark.adjust_sha256
        try:
            requests.append(
                RequestState(
                    request_id,
                    sent=mark.status if mark is not None else None,
                    sent_at=mark.sent_at if mark is not None and mark.status == "sent" else None,
                    answer=answer_of(stored),
                    adjust_sha256=sha,
                    reasks=mark.reasks if mark is not None else None,
                    reask_plan=mark.plan if mark is not None else None,
                )
            )
        except (ValueError, TypeError):
            unreadable = True
    base_id = next(
        (r.request_id for r in requests if r.kind in (RequestKind.TRADE, RequestKind.LIST) and r.sent == "sent"),
        None,
    )
    valid = None
    if base_id is not None:
        day_kind = DayKind.APPROVAL if request_kind(base_id) is RequestKind.TRADE else DayKind.LIST
        valid = valid_request(requests, base_id)
        unreadable = unreadable or valid is None
    try:
        closed = feedback_files.read_closed(paths, day) is not None
    except FeedbackFileError:
        closed, unreadable = False, True
    text_requests = tuple(
        r["request_id"] for r in state_requests
        if request_kind(r["request_id"]) in (RequestKind.REVISION, RequestKind.CONFIRM_ORIGINAL)
        and r["status"] in ("queued", "put")
    )
    return DayView(
        day=day, day_kind=day_kind, base_id=base_id, requests=tuple(requests), valid=valid,
        unreadable=unreadable, skipped=skipped, closed=closed, text_requests=text_requests, marks=marks,
    )
