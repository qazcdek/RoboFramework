"""매매 서비스의 피드백 반영(F6): 봇이 받은 글의 해석 결과로 그날의 안을 바꾸어 다시 승인받고, 2.5의 표로 주문한다.

판단은 roboframework.feedback.decide의 함수를, 파일은 roboframework.feedback.files의 함수를 그대로 부른다. 이 모듈은
파일을 읽어 값을 만들고 결과대로 쓰고 부르기만 한다. 켜는 설정(`ROBOFRAMEWORK_TELEGRAM_FEEDBACK=on`)이 있을 때만
TradingLoop가 만들어 부른다(끄면 가져오지도 않는다).

@doc: knowledge/semantic/design/Deploy.md#1311-피드백-반영f6-켤-때만
"""

import hashlib
import json
import logging
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roboframework.feedback import files as feedback_files
from roboframework.feedback.caps import approved_buys
from roboframework.feedback.change import ChangeError, plan_orders
from roboframework.feedback.decide import (
    FEEDBACK_REVISIONS_LIMIT,
    Answer,
    CheckedResult,
    DayKind,
    DayState,
    DryRunOutcome,
    FeedbackSchedule,
    FeedbackTick,
    NextAction,
    OrderDecision,
    Plan,
    RequestState,
    ResultCheck,
    TickDecision,
    after_dry_run,
    base_request_id,
    check_result,
    decide_order,
    next_action,
    pending_result,
)
from roboframework.feedback.files import (
    ClosedMark,
    DoneMark,
    FeedbackContext,
    FeedbackFileError,
    FeedbackPaths,
    InboxScan,
    InboxText,
    Interpreted,
)
from roboframework.feedback.message import (
    FAILURE_TEXT,
    change_lines,
    confirm_original_message,
    no_answer_notice,
    revision_message,
    skip_message,
    too_late_notice,
)
from roboframework.feedback.prompt import masked_for
from roboframework.market import Market, require_aware
from roboframework.services.feedback_view import DayView, answer_of, read_day_view
from roboframework.services.order_preview import (
    MESSAGE_LIMIT,
    PreviewError,
    order_list_messages,
    read_names,
    read_preview,
    read_previous_day,
    revised_summary_message,
    target_method,
)
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import AnswerFileError
from roboframework.trading.adjust import AdjustError, adjust_record

if TYPE_CHECKING:
    from roboframework.services.trading import TradingDayState, TradingLoop

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

# 봇이 마지막으로 받기에 성공한 때가 주문 시각보다 이만큼 넘게 앞이면 봇이 죽은 것으로 본다(13.11.3).
BOT_POLL_STALE = timedelta(minutes=3)
BOT_POLLED_NAME = "bot_polled.json"
# 상태 파일의 notices(13.4).
NOT_READ_NOTICE = "feedback_not_read"
NO_SERVICE_NOTICE = "feedback_no_service"
TOO_LATE_NOTICE = "feedback_too_late"
# 끈 판이 남긴 `started`(안이 없음)를 원래 안으로 이어 부를 때(그날 글이 없었을 때만) `order.reason`에 적는 값(13.11.4).
# @doc: knowledge/semantic/design/Deploy.md#13114-옛-판과-되돌리기
RESUMED_OFF_VERSION = "resumed_off_version"
_REASON_NOTICES = {"not_read": NOT_READ_NOTICE, "no_service": NO_SERVICE_NOTICE}
# order.detail(13.4).
SKIP_DETAIL = "feedback_skip"
NO_ANSWER_DETAIL = "feedback_no_answer"
UNCLEAR_DETAIL = "feedback_unclear"
ADJUST_CHANGED = "adjust changed"
SKIP_NOTE = "오늘은 쉬기로 했어요"
# 쉬기의 닫기와 알림을 다 했다(notices, 13.11.2).
SKIP_TOLD = "feedback_skip_told"
_OUTCOMES = {"revision": "revision", "confirm_original": "confirm_original"}
_UNCLEAR_TEXT = {
    "unreadable": "읽지 못한 파일이 있음",
    "uncertain_requests": "유효한 요청을 정할 수 없음",
    "stray_answer": "대체된 요청에 답이 있음",
    "no_put_revision": "승인한 바뀐 안을 넣은 기록이 없음",
}
NO_PUT_REVISION = "no_put_revision"
# 아침 요약의 끝 줄(13.11.1).
_PRIVACY_LINE = "계좌번호, 이메일, 금액은 적지 마세요. 적어도 가려서 읽어요."
_BLOCK_LINE = "지금 막으려면 /halt, 내일부터 자동 투자를 멈추려면 /auto off(다시 켤 때까지 이어져요)."
_RECEIVED_LINE = "받았다는 답이 없으면 전달되지 않은 것이에요."


def feedback_tail(*, list_day: bool, cutoff_at: datetime) -> tuple[str, ...]:
    """피드백을 켰을 때 아침 요약의 끝 줄(13.11.1). 승인하는 날은 빈 줄을 앞에 두고 붙이고, 목록 날은 끝 두 줄 대신 넣는다.

    @doc: knowledge/semantic/design/Deploy.md#13111-아침
    """
    until = require_aware(cutoff_at, "cutoff_at").astimezone(_KST).strftime("%H:%M")
    first = f"바꾸고 싶으면 이 대화에 글로 적어 주세요. 줄이거나 빼는 것만, 오늘 주문만 바꿀 수 있어요({until}까지)."
    if list_day:
        return (
            f"{first} 글을 보내면 오늘은 버튼으로 고른 안만 주문해요.",
            "짧은 인사도 글로 봐요. 글을 보낸 뒤 버튼을 누르지 않으면 오늘은 주문하지 않아요.",
            _RECEIVED_LINE,
            _PRIVACY_LINE,
            _BLOCK_LINE,
        )
    return ("", first, "버튼을 누르지 않으면 오늘은 주문하지 않아요. 짧은 인사도 글로 봐요.", _RECEIVED_LINE,
            _PRIVACY_LINE, _BLOCK_LINE)


class TradingFeedback:
    """매매 서비스의 피드백 반영. TradingLoop가 켰을 때만 만들어 아침, tick, 주문 단계에서 부른다.

    매매 고리의 상태 파일, 텔레그램 폴더, 시험 회차와 주문 회차를 그대로 쓴다(같은 패키지의 짝이다).

    @doc: knowledge/semantic/design/Deploy.md#1311-피드백-반영f6-켤-때만
    """

    def __init__(self, loop: "TradingLoop") -> None:
        self._loop = loop
        self.paths = FeedbackPaths(loop._settings.telegram_dir / "feedback")

    # ---- 아침(13.11.1)

    def tail(self, state: "TradingDayState") -> tuple[str, ...]:
        """그날 아침 요약의 끝 줄.

        @doc: knowledge/semantic/design/Deploy.md#13111-아침
        """
        return feedback_tail(list_day=not state.needs_approval, cutoff_at=self._schedule().cutoff_at)

    def write_context(
        self, state: "TradingDayState", preview_file: Path, names: Mapping[str, str], *, again: bool = False
    ) -> None:
        """아침 메시지를 넣기 전에 그날의 주문 목록을 쓴다. 이미 있으면(읽지 못해도) 다시 쓰지 않는다. 실패해도 알리지 않는다.

        `again`(목표가 바뀌어 다시 물음, 13.5.3)이면 새 주문으로 덮는다.

        @doc: knowledge/semantic/design/Deploy.md#13111-아침
        """
        day = state.day.isoformat()
        try:
            if not again and feedback_files.read_context(self.paths, day) is not None:
                return
        except FeedbackFileError:
            _LOG.error("the feedback context of %s is unreadable; not written again", day)
            return
        try:
            preview = json.loads(preview_file.read_text(encoding="utf-8"))
            cutoff = self._schedule().cutoff_at
            try:
                context = FeedbackContext(day, plan_orders(preview, names), cutoff_at=cutoff)
            except (ChangeError, ValueError, TypeError):
                # 이름이 목록의 모양에 맞지 않으면 이름 없이 쓴다.
                context = FeedbackContext(day, plan_orders(preview, {}), cutoff_at=cutoff)
            feedback_files.write_context(self.paths, context)
        except (OSError, ValueError, TypeError) as error:
            _LOG.error("cannot write the feedback context of %s: %s", day, type(error).__name__)

    # ---- 목표가 바뀐 날(13.5.3)

    def sent_ids(self, day: date) -> set[str]:
        """봇이 그날 보냈다고 적은 요청의 이름들. 읽지 못하면 비었다(새 이름이 겹치면 보내지 못해 주문하지 않는다).

        @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
        """
        try:
            return set(feedback_files.scan_sent(self.paths, day.isoformat()).marks)
        except FeedbackFileError:
            return set()

    def asked_again(self, state: "TradingDayState", request_id: str) -> "TradingDayState":
        """다시 물은 요청을 원래 안 확인으로 적는다(봇이 그 답을 유효한 답으로 읽게). 쓰기는 부른 쪽이 한다.

        @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
        """
        if any(r["request_id"] == request_id for r in state.requests):
            return state
        entry = {"request_id": request_id, "kind": "confirm_original", "status": "put"}
        return replace(state, requests=(*state.requests, entry))

    def close(self, day: date) -> None:
        """그날의 글 받기를 닫는다(주문하지 않고 끝낼 때).

        @doc: knowledge/semantic/design/Deploy.md#1353-목표가-바뀐-날-다시-묻기
        """
        self._sent_text(day.isoformat())

    def _is_current(self, state: "TradingDayState", view: DayView, request_id: str | None) -> bool:
        """그 요청이 지금의 목표를 보인 것인가. 다시 묻지 않은 날은 늘 참이다."""
        if not self._loop.is_asked_again(state):
            return True
        mark = view.marks.get(str(request_id))
        if mark is not None and mark.reasks is not None:
            request_id = mark.reasks  # `-k`는 다시 묻는 요청의 목표를 따른다
        if request_id == state.list_id:
            return not state.needs_approval  # 단추가 없는 이름이다. 새 목록을 보냈는지는 매매 고리가 본다
        return request_id in {self._loop.shown_name(state), *(r["request_id"] for r in state.requests)}

    # ---- tick마다(13.11.2)

    def tick(self, state: "TradingDayState") -> tuple["TradingDayState", bool]:
        """받은 글의 해석으로 할 일 하나를 한다. 시험 회차를 불렀는지도 돌려준다.

        @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
        """
        base_id = _morning_id(state)
        if base_id is None:
            return state, False
        day = state.day.isoformat()
        try:
            held = feedback_files.read_held(self.paths, day) is not None
        except FeedbackFileError:
            held = True  # 읽지 못하면 글을 보낸 날로 본다(주문을 줄이는 쪽)
        if not held:
            return state, False
        state = self._settle(state)
        schedule = self._schedule()
        inbox = feedback_files.scan_inbox(self.paths, day)
        pending, handled = self._results(day)
        latest = pending_result(pending)
        check = self._check(state, base_id, latest, inbox) if latest is not None and latest.status == "ok" else None
        view = self._view(day)
        is_current = view.valid is not None and self._is_current(state, view, view.valid.request_id)
        answer = view.valid.answer if view.valid is not None and is_current else None
        puts = [r for r in state.requests if r["status"] == "put"]
        tick = FeedbackTick(
            now=self._now(),
            schedule=schedule,
            held=True,
            results=pending,
            inbox_ids=frozenset(text.update_id for text in inbox.texts),
            handled_ids=frozenset(handled),
            latest_check=check,
            revisions_sent=sum(1 for r in puts if r["kind"] == "revision"),
            buttons_queued=len(puts),
            not_read_sent=NOT_READ_NOTICE in state.notices,
            no_service_sent=NO_SERVICE_NOTICE in state.notices,
            too_late_notified=TOO_LATE_NOTICE in state.notices,
            closed=view.closed,
            skipped=view.skipped,
            inbox_over_limit=inbox.over_limit,
            answered=str(answer) if answer is not None else None,
        )
        decision = next_action(tick)
        if decision.action not in (NextAction.NOTHING, NextAction.WAIT):
            _LOG.info("feedback of %s: %s (%s)", day, decision.action, decision.reason)
        for seq in decision.discard:
            self._done(day, seq, "discarded")
        if decision.action is NextAction.START_DRY_RUN:
            return self._revise(state, base_id, view, decision, latest, check, inbox), True
        if decision.action is NextAction.CONFIRM_ORIGINAL:
            texts = self._texts_of(latest, inbox) if decision.seq is not None else inbox.texts
            notes = check.interpretation if check is not None and decision.reason is None else None
            return self._confirm_original(state, base_id, view, decision.seq, decision.reason,
                                          skip_asked=decision.skip_asked, texts=texts, notes=notes), False
        if decision.action is NextAction.SKIP_DAY:
            return self._skip(state, view, decision, self._texts_of(latest, inbox)), False
        if decision.action is NextAction.NOTIFY_TOO_LATE:
            return self._too_late(state, decision), False
        return state, False

    def _results(self, day: str) -> tuple[tuple[Interpreted, ...], set[int]]:
        """done이 없는 결과들과 done이 있는 결과들의 update_id. done을 읽지 못하면 다루지 않은 것으로 본다."""
        pending: list[Interpreted] = []
        handled: set[int] = set()
        for item in feedback_files.read_interpreted(self.paths, day):
            try:
                done = feedback_files.read_done(self.paths, day, item.seq)
            except FeedbackFileError:
                done = None
            if done is None:
                pending.append(item)
            else:
                handled.update(item.update_ids)
        return tuple(pending), handled

    def _check(
        self, state: "TradingDayState", base_id: str, latest: Interpreted, inbox: InboxScan
    ) -> CheckedResult:
        """가장 늦은 결과를 원래 미리 보기와 그날의 목록으로 다시 본다. 둘 가운데 하나라도 읽지 못하면 invalid다."""
        try:
            context = feedback_files.read_context(self.paths, state.day.isoformat())
            preview = self._raw_preview(state, base_id)
        except (FeedbackFileError, OSError, ValueError):
            return CheckedResult(ResultCheck.INVALID)
        if context is None:
            return CheckedResult(ResultCheck.INVALID)
        return check_result(latest, context=context, texts=self._texts_of(latest, inbox), preview=preview)

    def _revise(
        self,
        state: "TradingDayState",
        base_id: str,
        view: DayView,
        decision: TickDecision,
        latest: Interpreted | None,
        check: CheckedResult | None,
        inbox: InboxScan,
    ) -> "TradingDayState":
        """바뀐 안: 조정 파일을 쓰고 `-r`을 적은 뒤 그 조정으로 시험 회차를 돌고, 끝에 따라 넣거나 버린다."""
        loop = self._loop
        day = state.day.isoformat()
        assert latest is not None and check is not None and check.caps is not None and decision.seq is not None
        seq = decision.seq
        try:
            original = self._raw_preview(state, base_id)
            record = adjust_record(original, max_quantities=dict(check.caps),
                                   targets_sha256=str((state.targets or {}).get("sha256")))
            request_id = self._next_id(state, view, base_id, "r")
            adjust = self._adjust_file(request_id)
            feedback_files.write_json_file(adjust, record)
            digest = hashlib.sha256(adjust.read_bytes()).hexdigest()
        except (OSError, ValueError, AdjustError) as error:
            _LOG.error("cannot write the adjust file of %s: %s", day, type(error).__name__)
            return self._confirm_original(state, base_id, view, seq, "dry_run_failed",
                                          texts=self._texts_of(latest, inbox))
        state = self._add(state, {"request_id": request_id, "kind": "revision", "adjust_sha256": digest,
                                  "status": "queued", "seq": seq})
        preview_file = loop._preview_file(state.day, request_id)
        copy = str((state.targets or {}).get("copy", ""))
        code: int | None = None
        timed_out = preview_ok = False
        preview = None
        if self._unchanged(state, adjust, digest):  # 첫째 해시 검사
            timeout = (decision.dry_run_timeout or timedelta(0)).total_seconds()
            result = loop._dry_run(copy, preview_file, max(timeout, 0.0), adjust=adjust)
            if loop._stop.is_set() and result.code is None:
                return self._set_status(state, request_id, "discarded")
            code, timed_out = result.code, result.code is None
            if self._unchanged(state, adjust, digest):  # 둘째 해시 검사
                try:
                    preview = read_preview(preview_file, state.day)
                    preview_ok = True
                except PreviewError as error:
                    _LOG.warning("cannot read the revised preview of %s: %s", day, error)
        now_ids = {text.update_id for text in feedback_files.scan_inbox(self.paths, day).texts}
        outcome = after_dry_run(
            exit_code=code, timed_out=timed_out, preview_ok=preview_ok, now=self._now(),
            schedule=self._schedule(), new_text=bool(now_ids - set(latest.update_ids)),
        )
        _LOG.info("revised dry run of %s ended: %s", request_id, outcome)
        if outcome is DryRunOutcome.QUEUE_REVISION and preview is not None:
            text, listing = self._revision_texts(state, view, preview, original, check, latest, inbox)
            if text is not None:
                return self._put(state, request_id, text, listing=listing, view=view, seq=seq)
            outcome = DryRunOutcome.CONFIRM_ORIGINAL
        state = self._set_status(state, request_id, "discarded")
        if outcome is DryRunOutcome.END_DAY_AUTO_OFF:
            return loop._end_auto_off(state, list_day=not state.needs_approval)
        if outcome is DryRunOutcome.DISCARD_NEW_TEXT:
            self._done(day, seq, "discarded")
        elif outcome is DryRunOutcome.CONFIRM_ORIGINAL:
            return self._confirm_original(state, base_id, view, seq, "dry_run_failed",
                                          texts=self._texts_of(latest, inbox))
        return state  # TOO_LATE: 아무것도 넣지 않고 done도 쓰지 않는다(다음 tick이 한 번 알린다)

    def _revision_texts(
        self,
        state: "TradingDayState",
        view: DayView,
        preview: Any,
        original: Mapping[str, Any],
        check: CheckedResult,
        latest: Interpreted,
        inbox: InboxScan,
    ) -> tuple[str | None, list[str]]:
        """바뀐 안의 버튼 메시지와 그 앞의 주문 목록. 만들지 못하거나 길이 한도를 넘으면 (None, [])."""
        loop = self._loop
        settings = loop._settings
        tag = self._tag()
        try:
            context = feedback_files.read_context(self.paths, state.day.isoformat())
            if context is None or check.interpretation is None or check.caps is None:
                raise ValueError("no context or interpretation")
            names = read_names(settings.data_dir, state.day)
            listing = order_list_messages(preview, names, tag=tag)
            summary = revised_summary_message(
                preview, names, method=target_method(Path(str((state.targets or {}).get("copy", "")))),
                listed=len(listing), tag=tag,
                previous=read_previous_day(settings.trading_dir / "journal.jsonl", state.day),
            )
            interpretation = check.interpretation
            sent = sum(1 for r in state.requests if r["kind"] == "revision" and r["status"] == "put")
            message = revision_message(
                header=f"{tag} {state.day}",
                texts=masked_for(context.orders, [text.text for text in self._texts_of(latest, inbox)]),
                lines=change_lines(context.orders, approved_buys(original), check.caps),
                not_understood=interpretation.not_understood,
                refused=interpretation.refused,
                dropped_quotes=interpretation.dropped_quotes,
                deadline=self._deadline(),
                revisions_left=max(FEEDBACK_REVISIONS_LIMIT - sent - 1, 0),
            )
        except (PreviewError, FeedbackFileError, ChangeError, ArithmeticError, ValueError, TypeError) as error:
            _LOG.warning("cannot make the revision message of %s: %s", state.day, type(error).__name__)
            return None, []
        text = f"{message}\n\n{summary}"
        if len(text) > MESSAGE_LIMIT:
            _LOG.warning("the revision message of %s is too long", state.day)
            return None, []
        return text, listing

    def _confirm_original(
        self,
        state: "TradingDayState",
        base_id: str,
        view: DayView,
        seq: int | None,
        reason: str | None,
        *,
        skip_asked: bool = False,
        texts: Sequence[InboxText] = (),
        notes: Any = None,
    ) -> "TradingDayState":
        """원래 안 확인 `-c<n>`을 적고 넣는다. 결과가 있으면 done을, 해석 없이 넣었으면 그 까닭의 notices를 쓴다."""
        orders = self._context_orders(state)
        if reason is not None and reason not in FAILURE_TEXT:
            reason = "error"  # 모르는 실패 종류도 원래 안 확인으로 묻는다
        message = confirm_original_message(
            header=f"{self._tag()} {state.day}",
            texts=masked_for(orders, [text.text for text in texts]),
            deadline=self._deadline(),
            failure=reason,
            skip_asked=skip_asked,
            not_understood=notes.not_understood if notes is not None else (),
            refused=notes.refused if notes is not None else (),
            dropped_quotes=notes.dropped_quotes if notes is not None else 0,
        )
        request_id = self._next_id(state, view, base_id, "c")
        entry: dict[str, Any] = {"request_id": request_id, "kind": "confirm_original", "status": "queued"}
        if seq is not None:
            entry["seq"] = seq
        elif reason in _REASON_NOTICES:
            entry["reason"] = reason
        state = self._add(state, entry)
        return self._put(state, request_id, message, listing=[], view=view, seq=seq)

    def _put(
        self,
        state: "TradingDayState",
        request_id: str,
        text: str,
        *,
        listing: Sequence[str],
        view: DayView,
        seq: int | None,
    ) -> "TradingDayState":
        """적어 둔 요청을 보낼 함에 넣고(supersedes는 유효한 요청) put으로 적은 뒤 done을 쓴다."""
        folder = self._loop._folder
        supersedes = view.valid.request_id if view.valid is not None else None
        # 앞의 목표에 한 답이 새 요청을 막지 않게 한다(13.5.3).
        again = supersedes is not None and not self._is_current(state, view, supersedes)
        try:
            for item in listing:
                folder.post_text(item)
            folder.post_confirmation(request_id, text, expires_at=self._schedule().expires_at,
                                     supersedes=None if again else supersedes, again=again)
        except (OSError, ValueError) as error:
            _LOG.error("cannot leave %s in the outbox: %s", request_id, type(error).__name__)
            return self._set_status(state, request_id, "discarded")
        return self._finish_put(state, request_id)

    def _finish_put(self, state: "TradingDayState", request_id: str) -> "TradingDayState":
        """put으로 적고(해석 없는 확인은 그 notices도) 그 결과의 done을 쓴다."""
        entry = next(r for r in state.requests if r["request_id"] == request_id)
        notices = state.notices
        notice = _REASON_NOTICES.get(str(entry.get("reason")))
        if notice is not None and notice not in notices:
            notices = (*notices, notice)
        state = replace(state, notices=notices)
        state = self._set_status(state, request_id, "put")
        seq = entry.get("seq")
        if isinstance(seq, int):
            self._done(state.day.isoformat(), seq, _OUTCOMES[entry["kind"]])
        return state

    def _skip(
        self, state: "TradingDayState", view: DayView, decision: TickDecision, texts: Sequence[InboxText]
    ) -> "TradingDayState":
        """오늘 쉬기(3.4): 주문하지 않는다고 먼저 적고, 버튼을 닫고 알린 뒤 done을 쓴다."""
        target = view.valid.request_id if view.valid is not None else _morning_id(state)
        order: dict[str, Any] = {"status": "skipped", "detail": SKIP_DETAIL, "at": self._now().isoformat()}
        if decision.seq is not None:
            order["seq"] = decision.seq
        if target is not None:
            order["close"] = target
        state = replace(state, approval="rejected" if state.needs_approval else "skipped", order=order)
        self._loop._days.write(state, durable=True)
        return self._tell_skip(state, texts)

    def _tell_skip(self, state: "TradingDayState", texts: Sequence[InboxText]) -> "TradingDayState":
        """쉬기의 버튼 닫기와 알림, done을 하고 다 했다고 남긴다. 보낼 함에 같은 닫기가 있으면 다시 넣지 않는다."""
        loop = self._loop
        order = state.order or {}
        target = order.get("close")
        try:
            if isinstance(target, str) and not self._close_waiting(target):
                loop._folder.post_close_confirmation(target, SKIP_NOTE)
            loop._folder.post_text(skip_message(header=f"{self._tag()} {state.day}",
                                                texts=masked_for(self._context_orders(state),
                                                                 [text.text for text in texts])))
        except (OSError, ValueError) as error:
            _LOG.error("cannot tell the skipped day %s: %s", state.day, type(error).__name__)
            return state
        seq = order.get("seq")
        if isinstance(seq, int) and self._done_missing(state.day.isoformat(), seq):
            self._done(state.day.isoformat(), seq, "skip")
        state = replace(state, notices=(*state.notices, SKIP_TOLD))
        loop._days.write(state, durable=True)
        return state

    def _close_waiting(self, request_id: str) -> bool:
        try:
            return any(
                item.content is not None and item.content.get("kind") == "close_confirmation"
                and item.content.get("request_id") == request_id
                for item in self._loop._folder.outbox()
            )
        except OSError:
            return False

    def finish(self, state: "TradingDayState") -> None:
        """끝난 날을 볼 때: 쉬기를 적은 뒤 알리기 전에 죽었으면 닫기와 알림을 마저 한다(13.11.2).

        @doc: knowledge/semantic/design/Deploy.md#13112-tick마다
        """
        order = state.order or {}
        if order.get("detail") != SKIP_DETAIL or SKIP_TOLD in state.notices:
            return
        _LOG.warning("the skipped day %s was not told before a restart; telling it now", state.day)
        texts: tuple[InboxText, ...] = ()
        seq = order.get("seq")
        if isinstance(seq, int):
            day = state.day.isoformat()
            item = next((i for i in feedback_files.read_interpreted(self.paths, day) if i.seq == seq), None)
            texts = self._texts_of(item, feedback_files.scan_inbox(self.paths, day))
        self._tell_skip(state, texts)

    def _too_late(self, state: "TradingDayState", decision: TickDecision) -> "TradingDayState":
        answered = {"too_late_approved": "approved", "too_late_rejected": "rejected"}.get(str(decision.reason))
        text = too_late_notice(
            header=f"{self._tag()} {state.day}",
            list_day=not state.needs_approval,
            has_button=decision.reason == "too_late_buttons",
            answered=answered,
        )
        self._loop._post(text)
        state = replace(state, notices=(*state.notices, TOO_LATE_NOTICE))
        self._loop._days.write(state, durable=True)
        return state

    def _settle(self, state: "TradingDayState") -> "TradingDayState":
        """넣기 전후에 죽어 queued로 남은 요청을 정리한다: 보낼 함이나 sent/에 있으면 put(남은 done과 notices도), 아니면 discarded."""
        day = state.day.isoformat()
        for entry in state.requests:
            # put으로 적은 뒤 done을 쓰기 전에 죽었으면 done을 마저 쓴다(같은 결과로 두 번 넣지 않게).
            seq = entry.get("seq")
            if entry["status"] == "put" and isinstance(seq, int) and self._done_missing(day, seq):
                self._done(day, seq, _OUTCOMES[entry["kind"]])
        queued = [r["request_id"] for r in state.requests if r["status"] == "queued"]
        if not queued:
            return state
        try:
            posted = {
                str(item.content.get("request_id"))
                for item in self._loop._folder.outbox()
                if item.content is not None and item.content.get("kind") == "confirmation"
            }
        except OSError:
            posted = set()
        for request_id in queued:
            try:
                marked = feedback_files.read_sent(self.paths, request_id) is not None
            except FeedbackFileError:
                marked = True  # 표시가 있다(읽지 못해도 보낸 것일 수 있으니 버리지 않는다)
            if request_id in posted or marked:
                _LOG.warning("%s was left in the outbox before a restart; marked put", request_id)
                state = self._finish_put(state, request_id)
            else:
                state = self._set_status(state, request_id, "discarded")
        return state

    # ---- 주문 단계(13.11.3)

    def order(self, state: "TradingDayState") -> None:
        """closed를 먼저 쓰고 held를 읽어 decide_order대로 주문한다. 다시 켜졌으면 started에 적은 안으로만 부른다.

        @doc: knowledge/semantic/design/Deploy.md#13113-주문-단계
        """
        loop = self._loop
        day = state.day
        started = state.order or {}
        if started.get("status") == "started" and "plan" not in started:
            # 끈 판(또는 옛 판)이 주문 명령을 부른 뒤 죽은 날이다. 끈 판은 원래 안만 부르고, 요청을 다루던 날이나
            # 승인이 없는 날에는 부르지 않으므로 그 안은 원래 안이다. 끈 판이 다시 켜졌을 때와 같게 원래 안으로
            # 이어 부른다(13.11.4). 승인하는 날인데 승인이 적혀 있지 않으면 알 수 없으므로 부르지 않고 알린다.
            # 그날 글을 보냈으면(S65) 고르지 않은 원래 안으로 주문하지 않는다. 글이 없던 날만 잇는다.
            if self._sent_text(day.isoformat()) or (state.needs_approval and state.approval != "approved"):
                loop.tell_unconfirmed(state)
                return
            decision = OrderDecision(Plan.ORIGINAL, RESUMED_OFF_VERSION)
        elif started.get("status") == "started":
            decision = OrderDecision(
                Plan(started["plan"]), str(started.get("reason", "")), started.get("request_id"),
                started.get("adjust_sha256"),
            )
        else:
            # 넣은 뒤 put으로 적기 전에 죽은 요청을 먼저 정리한다(승인한 바뀐 안을 찾지 못하는 일이 없게).
            state = self._settle(state)
            decision = self._decide(state)
            state = replace(state, approval=self._approval(state, decision))
            loop._days.write(state)
        _LOG.info("order decision of %s: %s (%s)", day, decision.plan, decision.reason)
        if decision.plan is Plan.NONE:
            self._no_order(state, decision)
            return
        fields = {"plan": str(decision.plan), "reason": decision.reason, "request_id": decision.request_id}
        extra: tuple[str, ...] = ()
        if decision.plan is Plan.REVISED:
            adjust = self._approved_adjust(state, decision.adjust_sha256)
            if adjust is None:
                # 넣은 기록이 없다. 조정 파일이 바뀐 것이 아니므로 그렇게 말하지 않는다.
                self._no_order(state, replace(decision, plan=Plan.NONE, reason=NO_PUT_REVISION))
                return
            # 셋째 해시 검사: 부르기 바로 전에 사본과 조정 파일을 본다.
            if not self._unchanged(state, adjust, str(decision.adjust_sha256)):
                loop._post(f"[매매] {day} 승인한 바뀐 안의 조정 파일이 바뀌어 오늘은 주문하지 않았다.")
                loop._days.write(replace(state, order={"status": "skipped", "detail": ADJUST_CHANGED}))
                return
            fields["adjust_sha256"] = decision.adjust_sha256
            extra = ("--adjust", str(adjust), "--adjust-sha256", str(decision.adjust_sha256))
        note = self._bot_dead_note() if decision.reason == "list_as_is" else None
        loop._place_order(state, extra_args=extra, order_fields=fields, extra_note=note)

    def _sent_text(self, day: str) -> bool:
        """그날 글을 보냈는가. closed를 먼저 써 이 뒤의 글을 막는다. 쓰거나 읽지 못하면 보낸 날로 본다."""
        try:
            feedback_files.write_closed(self.paths, ClosedMark(day, self._now()))
            return feedback_files.read_held(self.paths, day) is not None
        except (FeedbackFileError, OSError, ValueError) as error:
            _LOG.error("cannot tell if a text was sent on %s: %s", day, type(error).__name__)
            return True

    def _decide(self, state: "TradingDayState") -> OrderDecision:
        """closed를 쓴 뒤 그날의 상태로 decide_order를 부른다. closed를 쓰지 못하면 읽지 못한 날이다."""
        day = state.day.isoformat()
        unreadable = False
        try:
            feedback_files.write_closed(self.paths, ClosedMark(day, self._now()))
        except (OSError, ValueError) as error:
            _LOG.error("cannot write closed for %s: %s", day, type(error).__name__)
            unreadable = True
        try:
            held = feedback_files.read_held(self.paths, day) is not None
        except FeedbackFileError:
            held, unreadable = True, True
        view = self._view(day)
        kind = DayKind.APPROVAL if state.needs_approval else DayKind.LIST
        base_id = base_request_id(kind, day)
        requests = list(view.requests)
        if not any(r.request_id == base_id for r in requests):
            try:
                stored = self._loop._folder.read_answer_checked(base_id)
                requests.append(RequestState(base_id, answer=answer_of(stored)))
            except (AnswerFileError, ValueError):
                unreadable = True
                requests.append(RequestState(base_id))
        if self._loop.is_asked_again(state):
            # 앞의 목표에 한 답은 없는 것으로 본다(13.5.3). 두면 "대체된 요청에 답이 있음"으로 새 승인도 막힌다.
            requests = [r if self._is_current(state, view, r.request_id) else replace(r, answer=None) for r in requests]
        return decide_order(DayState(
            day=day, day_kind=kind, requests=tuple(requests), held=held, skipped=view.skipped,
            unreadable=unreadable or view.unreadable,
        ))

    @staticmethod
    def _approval(state: "TradingDayState", decision: OrderDecision) -> str | None:
        if not state.needs_approval:
            return state.approval
        if decision.counts_as_approved:
            return "approved"
        return "rejected" if decision.reason in ("rejected", "skipped") else "expired"

    def _no_order(self, state: "TradingDayState", decision: OrderDecision) -> None:
        loop = self._loop
        day = state.day
        reason = decision.reason
        if reason == "held_no_answer":
            loop._post(no_answer_notice(header=f"[매매] {day}"))
            detail = NO_ANSWER_DETAIL
        elif reason in ("rejected", "no_answer"):
            why = "거절" if reason == "rejected" else "만료"
            loop._post(f"[매매] {day} 승인이 없어({why}) 오늘은 주문하지 않았다.")
            detail = "rejected" if reason == "rejected" else "expired"
        elif reason == "skipped":
            detail = SKIP_DETAIL
        else:
            loop._post(
                f"[매매] {day} 오늘 요청과 답의 상태를 확실히 알 수 없어 주문하지 않았다"
                f"({_UNCLEAR_TEXT.get(reason, reason)})."
            )
            detail = UNCLEAR_DETAIL
        loop._days.write(replace(state, order={"status": "skipped", "detail": detail}))

    def _approved_adjust(self, state: "TradingDayState", digest: object) -> Path | None:
        """승인한 해시를 가진, 넣은 `-r` 가운데 마지막의 조정 파일. 없으면 None이다."""
        for entry in reversed(state.requests):
            if entry["kind"] == "revision" and entry["status"] == "put" and entry.get("adjust_sha256") == digest:
                return self._adjust_file(entry["request_id"])
        return None

    def _bot_dead_note(self) -> str | None:
        """봇이 마지막으로 받은 때가 주문 시각보다 BOT_POLL_STALE 넘게 앞이면 결과 알림의 첫 줄에 붙일 글."""
        polled: datetime | None = None
        try:
            data = feedback_files.read_json_file(self.paths.root / BOT_POLLED_NAME, 4096)
            if isinstance(data, dict) and data.get("format") == "roboframework.feedback-bot-polled":
                polled = require_aware(datetime.fromisoformat(str(data.get("polled_at"))), "polled_at")
        except (FeedbackFileError, ValueError, TypeError):
            polled = None
        if polled is not None and self._now() - polled <= BOT_POLL_STALE:
            return None
        when = polled.astimezone(_KST).strftime("%H:%M") if polled is not None else "기록 없음"
        return (f"봇이 글을 받지 못하고 있어요(마지막으로 받은 때 {when}). "
                "보낸 글이 있었다면 반영하지 못한 채 원래 안대로 주문했어요.")

    # ---- 도움

    def _view(self, day: str) -> DayView:
        loop = self._loop
        return read_day_view(self.paths, loop._folder, loop._settings.trading_dir, day)

    def _schedule(self) -> FeedbackSchedule:
        return FeedbackSchedule(self._loop._expires_at)

    def _deadline(self) -> str:
        return self._schedule().expires_at.astimezone(_KST).strftime("%H:%M")

    def _now(self) -> datetime:
        return self._loop._now()

    def _tag(self) -> str:
        from roboframework.services.trading import account_tag

        return account_tag(self._loop._settings.trading_dir)

    def _raw_preview(self, state: "TradingDayState", base_id: str) -> dict[str, Any]:
        path = self._loop._preview_file(state.day, base_id)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("preview must be an object")
        return data

    def _context_orders(self, state: "TradingDayState") -> tuple[Any, ...]:
        try:
            context = feedback_files.read_context(self.paths, state.day.isoformat())
        except FeedbackFileError:
            return ()
        return context.orders if context is not None else ()

    @staticmethod
    def _texts_of(latest: Interpreted | None, inbox: InboxScan) -> tuple[InboxText, ...]:
        if latest is None:
            return ()
        ids = set(latest.update_ids)
        return tuple(text for text in inbox.texts if text.update_id in ids)

    def _adjust_file(self, request_id: str) -> Path:
        return self._loop._settings.trading_dir / "service" / "adjust" / f"{request_id}.json"

    def _unchanged(self, state: "TradingDayState", adjust: Path, digest: str) -> bool:
        """목표 사본과 조정 파일의 해시가 적어 둔 것과 같은지(세 번의 해시 검사)."""
        try:
            same = hashlib.sha256(adjust.read_bytes()).hexdigest() == digest
        except OSError:
            return False
        return same and self._loop._targets_unchanged(state)

    def _next_id(self, state: "TradingDayState", view: DayView, base_id: str, letter: str) -> str:
        from roboframework.feedback.decide import next_request_id

        used = sorted({*(r["request_id"] for r in state.requests), *view.marks, *(r.request_id for r in view.requests)})
        return next_request_id(base_id, letter, used)

    def _add(self, state: "TradingDayState", entry: dict[str, Any]) -> "TradingDayState":
        state = replace(state, requests=(*state.requests, entry))
        self._loop._days.write(state, durable=True)
        return state

    def _set_status(self, state: "TradingDayState", request_id: str, status: str) -> "TradingDayState":
        entries = tuple({**r, "status": status} if r["request_id"] == request_id else r for r in state.requests)
        state = replace(state, requests=entries)
        self._loop._days.write(state, durable=True)
        return state

    def _done_missing(self, day: str, seq: int) -> bool:
        try:
            return feedback_files.read_done(self.paths, day, seq) is None
        except FeedbackFileError:
            return False  # 읽지 못하는 done은 덮어쓰지 않는다

    def _done(self, day: str, seq: int, outcome: str) -> None:
        try:
            feedback_files.write_done(self.paths, DoneMark(day, seq, self._now(), outcome))
        except (OSError, ValueError) as error:
            _LOG.error("cannot write done for %s-%s: %s", day, seq, type(error).__name__)


def _morning_id(state: "TradingDayState") -> str | None:
    """아침 메시지를 보낸 날의 요청 이름(`trade-<날짜>`나 `list-<날짜>`). 보내지 않았으면 None이다.

    다시 물은 날(13.5.3)도 뒤의 요청과 미리 보기는 늘 쓰는 이름에 붙는다.
    """
    if state.is_asked_again:
        return state.request_id if str(state.asked_id).startswith(state.request_id) else state.list_id
    return state.asked_id
