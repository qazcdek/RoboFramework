"""피드백 서비스: 그날 받은 글을 모아 가리고 LLM으로 해석해 결과만 `feedback/interpreted/`에 쓴다.

텔레그램, 보낼 함, 답 파일, 주문 경로(broker·risk·trading)에 닿지 않는다.

@doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
"""

import datetime as dt
import fcntl
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.feedback.change import ChangeError, parse_answer, response_schema
from roboframework.feedback.files import (
    STATE_FORMAT,
    STATE_FORMAT_VERSION,
    STATE_MAX_BYTES,
    STATE_STATUSES,
    FeedbackContext,
    FeedbackFileError,
    FeedbackPaths,
    InboxText,
    Interpreted,
    context_sha256,
    read_context,
    read_inbox,
    remove_temp_files,
    scan_inbox,
    read_interpreted,
    read_interpreted_file,
    read_json_file,
    write_interpreted,
    write_json_file,
)
from roboframework.feedback.prompt import build_messages, masked_for, masked_joined
from roboframework.llm import LLMClient, LLMError, create_llm

# LLM 비용 기록과 하루 부르는 수 한도의 caller.
# @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
FEEDBACK_CALLER = "feedback"
# 하루에 LLM을 부르는 수(2.1). LLM 설정의 caller 한도와 따로 서비스도 센다.
# @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
FEEDBACK_CALLS_LIMIT = 6
# 그날 받은 글을 이은 길이의 한도(글자 수, 2.1).
# @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
FEEDBACK_JOINED_LIMIT = 1000
# 한 시도와 다시 부르기를 합친 시간 한도(초, 2.1).
# @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
FEEDBACK_LLM_TIMEOUT = 60.0
# @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
FEEDBACK_LLM_TOTAL_TIMEOUT = 90.0
# 답과 생각 토큰을 합친 출력 한도. 근거는 13.3.
# @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
FEEDBACK_MAX_OUTPUT_TOKENS = 6144
# 마지막 글이 온 뒤 이만큼(초) 조용하면 부른다.
# @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
FEEDBACK_QUIET_SECONDS = 10.0
# 글이 계속 오면 새 글 가운데 첫 글에서 이만큼(초) 뒤에 부른다.
# @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
FEEDBACK_GATHER_SECONDS = 60.0
# 받은 글을 다시 보는 간격(초).
# @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
FEEDBACK_POLL_SECONDS = 5.0
# 그날을 정하는 시간대.
# @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
KST = ZoneInfo("Asia/Seoul")
# 피드백 서비스의 로거 이름.
# @doc: knowledge/semantic/design/EngineFeedback.md#134-실패의-종류
LOGGER_NAME = "roboframework.feedback"

_logger = logging.getLogger(LOGGER_NAME)
_LOCK_NAME = "service.lock"
_FAILURE_BY_LLM = {
    "budget": "budget",
    "ledger": "ledger",
    "blocked": "blocked",
    "network": "network",
    "server": "network",
    "rate_limit": "network",
    "bad_request": "bad_request",
    "truncated": "malformed",
    "empty": "malformed",
    "malformed": "malformed",
}


class FeedbackBusyError(RuntimeError):
    """다른 피드백 서비스가 같은 폴더를 쓰고 있다.

    @doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
    """


def failure_kind(error: BaseException) -> str:
    """부르기의 예외를 결과 파일의 짧은 종류로 바꾼다. 예외의 글은 보지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#134-실패의-종류
    """
    if isinstance(error, LLMError):
        if str(getattr(error, "cause", None) or "") == "timeout":
            return "timeout"
        return _FAILURE_BY_LLM.get(str(error.kind), "error")
    if isinstance(error, TimeoutError):
        return "timeout"
    return "error"


@dataclass
class _Entry:
    seq: int
    update_ids: tuple[int, ...]
    status: str
    called: bool


class FeedbackService:
    """피드백 서비스 하나. run_once가 한 바퀴, serve가 멈출 때까지 바퀴를 돈다.

    llm_factory는 부를 때마다 LLM을 만든다(기본은 create_llm("feedback"), 유료).

    @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
    """

    def __init__(
        self,
        paths: FeedbackPaths,
        *,
        llm_factory: Callable[[], LLMClient] | None = None,
        clock: Callable[[], dt.datetime] | None = None,
    ) -> None:
        self.paths = paths
        self._llm_factory = llm_factory or (lambda: create_llm(FEEDBACK_CALLER))
        self._clock = clock or (lambda: dt.datetime.now(dt.UTC))
        self._seen: dict[int, dt.datetime] = {}
        self._skipped: dict[str, int] = {}

    def today(self) -> str:
        """지금 한국 날짜(YYYY-MM-DD)."""
        now = self._clock()
        if now.utcoffset() is None:
            raise ValueError("clock must return a timezone-aware datetime")
        return now.astimezone(KST).date().isoformat()

    def run_once(self) -> tuple[Interpreted, ...]:
        """한 바퀴: 다시 켜진 것을 정리하고, 그날 새 글이 있으면 모두 함께 해석해 결과를 쓴다.

        파일이 없거나 읽지 못하면 건너뛰고 죽지 않는다. 쓴 결과를 돌려준다.
        """
        day = self.today()
        entries = self._load_state(day)
        if entries is None:
            return ()
        written: list[Interpreted] = []
        self._recover(day, entries, written)
        for _ in range(FEEDBACK_CALLS_LIMIT + 2):
            scan = scan_inbox(self.paths, day)
            self._note_skipped(day, scan.skipped)
            texts = scan.texts
            covered = {update_id for entry in entries for update_id in entry.update_ids}
            ids = tuple(text.update_id for text in texts)
            if scan.over_limit:
                # 하루 글이 너무 많다. 앞의 글을 이미 해석했어도 말없이 묻지 않고 too_many를 한 번 쓰며,
                # 그날은 더 부르지 않는다(covered 검사보다 먼저 본다).
                if ids and not any(item.kind == "too_many" for item in read_interpreted(self.paths, day)):
                    written.append(self._finish(day, entries, ids, "too_many", called=False))
                break
            if not ids or set(ids) <= covered:
                break
            try:
                context = read_context(self.paths, day)
            except FeedbackFileError:
                written.append(self._finish(day, entries, ids, "context", called=False))
                break
            if context is None:
                # 매매 서비스가 아직 목록을 쓰지 않았다. 다음 바퀴에 본다.
                break
            digest = context_sha256(context)
            if not self._ready([text for text in texts if text.update_id not in covered], context):
                # 글이 이어 오는 중이다. 조용해지거나 모으는 시간이 끝나면 한 번에 부른다.
                break
            masked = masked_for(context.orders, [text.text for text in texts])
            joined = masked_joined(masked)
            if sum(len(text.text) for text in texts) > FEEDBACK_JOINED_LIMIT:
                written.append(self._finish(day, entries, ids, "too_long", called=False, digest=digest))
                break
            if sum(1 for entry in entries if entry.called) >= FEEDBACK_CALLS_LIMIT:
                written.append(self._finish(day, entries, ids, "call_limit", called=False, digest=digest))
                break
            entry = _Entry(seq=_next_seq(entries), update_ids=ids, status="calling", called=True)
            entries.append(entry)
            # 부르기 전에 적어 둔다. 부른 뒤 결과를 쓰기 전에 죽어도 같은 글을 다시 부르지 않는다.
            self._save_state(day, entries)
            answer, kind, usage = self._call(build_messages(context.orders, masked), context.orders)
            latest = {text.update_id for text in read_inbox(self.paths, day)}
            if not latest <= set(ids):
                # 해석하는 동안 새 글이 왔다. 이 답은 버리고 모든 글로 다시 해석한다.
                entry.status = "discarded"
                self._save_state(day, entries)
                _logger.info("feedback day=%s seq=%d discarded: new text arrived %s", day, entry.seq, usage)
                continue
            if answer is not None:
                try:
                    interpretation = parse_answer(answer, orders=context.orders, masked_text=joined)
                except ChangeError:
                    kind = "malformed"
                else:
                    result = Interpreted.ok(day, entry.seq, ids, interpretation, context_sha256=digest)
                    written.append(self._write(day, entries, entry, result, usage))
                    break
            failed = Interpreted.failed(day, entry.seq, ids, kind, context_sha256=digest)
            written.append(self._write(day, entries, entry, failed, usage))
            break
        return tuple(written)

    def serve(self, stop: threading.Event, *, poll_seconds: float = FEEDBACK_POLL_SECONDS) -> None:
        """stop이 설정될 때까지 바퀴를 돈다. 한 바퀴가 예외로 끝나도 종류만 남기고 이어 간다.

        같은 폴더를 다른 서비스가 쓰고 있으면 FeedbackBusyError.
        """
        self.paths.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(self.paths.state_dir / _LOCK_NAME, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise FeedbackBusyError("another feedback service holds the lock") from None
            # 앞서 죽으며 남긴 임시 파일을 지운다(잠금을 쥔 뒤라 다른 서비스가 쓰는 중인 것은 없다).
            removed = remove_temp_files(self.paths.interpreted_dir) + remove_temp_files(self.paths.state_dir)
            if removed:
                _logger.info("feedback removed %d leftover temporary files", removed)
            while not stop.is_set():
                try:
                    self.run_once()
                except Exception as error:
                    _logger.error("feedback round failed: %s", type(error).__name__)
                stop.wait(poll_seconds)
        finally:
            os.close(lock)

    # ---- 안쪽

    def _call(self, messages: Any, orders: Any) -> tuple[str | None, str, str]:
        try:
            llm = self._llm_factory()
            completion = llm.complete(
                messages,
                max_output_tokens=FEEDBACK_MAX_OUTPUT_TOKENS,
                timeout_seconds=FEEDBACK_LLM_TIMEOUT,
                total_timeout_seconds=FEEDBACK_LLM_TOTAL_TIMEOUT,
                response_schema=response_schema(orders),
            )
        except Exception as error:
            kind = failure_kind(error)
            return None, kind, f"error={type(error).__name__}"
        usage = completion.usage
        note = (
            f"model={completion.model} in={usage.input_tokens} out={usage.output_tokens} "
            f"thought={usage.thought_tokens}"
        )
        return completion.text, "malformed", note

    def _write(self, day: str, entries: list[_Entry], entry: _Entry, result: Interpreted, note: str) -> Interpreted:
        write_interpreted(self.paths, result)
        entry.status = "written"
        self._save_state(day, entries)
        _logger.info(
            "feedback day=%s seq=%d ids=%s status=%s kind=%s changes=%d %s",
            day,
            result.seq,
            list(result.update_ids),
            result.status,
            result.kind,
            len(result.changes),
            note,
        )
        return result

    def _finish(
        self,
        day: str,
        entries: list[_Entry],
        ids: tuple[int, ...],
        kind: str,
        *,
        called: bool,
        digest: str | None = None,
    ) -> Interpreted:
        entry = _Entry(seq=_next_seq(entries), update_ids=ids, status="calling", called=called)
        entries.append(entry)
        result = Interpreted.failed(day, entry.seq, ids, kind, context_sha256=digest)
        return self._write(day, entries, entry, result, "llm=not_called")

    def _ready(self, new_texts: list[InboxText], context: FeedbackContext) -> bool:
        # 받은 때는 보낸 시각과 이 서비스가 처음 본 시각 가운데 이른 것이다(시계가 어긋난 보낸 시각에 매이지 않게).
        now = self._clock()
        arrived = []
        for text in new_texts:
            seen = self._seen.setdefault(text.update_id, now)
            arrived.append(min(text.sent_at, seen))
        if not arrived:
            return True
        deadline = min(arrived) + dt.timedelta(seconds=FEEDBACK_GATHER_SECONDS)
        if context.cutoff_at is not None:
            # 끝 시각 가까이에서는 기다리다 늦지 않게 끝 시각에서 기다림을 멈춘다.
            deadline = min(deadline, context.cutoff_at)
        return now >= max(arrived) + dt.timedelta(seconds=FEEDBACK_QUIET_SECONDS) or now >= deadline

    def _note_skipped(self, day: str, skipped: int) -> None:
        if skipped != self._skipped.get(day, 0):
            self._skipped[day] = skipped
            _logger.warning("feedback day=%s skipped %d unreadable inbox files", day, skipped)

    def _recover(self, day: str, entries: list[_Entry], written: list[Interpreted]) -> None:
        for entry in entries:
            if entry.status != "calling":
                continue
            path = self.paths.interpreted_file(day, entry.seq)
            try:
                read_interpreted_file(path)
            except FeedbackFileError:
                # 부른 뒤 결과를 쓰기 전에 죽었다. 다시 부르지 않고 실패로 남긴다.
                result = Interpreted.failed(day, entry.seq, entry.update_ids, "interrupted")
                written.append(self._write(day, entries, entry, result, "recovered"))
            else:
                entry.status = "written"
                self._save_state(day, entries)

    def _load_state(self, day: str) -> list[_Entry] | None:
        try:
            data = read_json_file(self.paths.state_file(day), STATE_MAX_BYTES)
        except FeedbackFileError as error:
            _logger.error("feedback state for %s is unusable, not calling today: %s", day, type(error).__name__)
            return None
        if data is None:
            # 상태가 없는데 그날 결과가 있으면(상태를 잃음) 결과로 다시 세운다. 같은 글을 다시 부르지 않게.
            return [_Entry(item.seq, item.update_ids, "written", True) for item in read_interpreted(self.paths, day)]
        try:
            if (
                not isinstance(data, dict)
                or set(data) != {"format", "format_version", "day", "entries"}
                or data["format"] != STATE_FORMAT
                or data["format_version"] != STATE_FORMAT_VERSION
                or data["day"] != day
                or not isinstance(data["entries"], list)
            ):
                raise ValueError("wrong state shape")
            entries = []
            for item in data["entries"]:
                if not isinstance(item, dict) or set(item) != {"seq", "update_ids", "status", "called"}:
                    raise ValueError("wrong entry shape")
                ids = item["update_ids"]
                if (
                    type(item["seq"]) is not int
                    or not isinstance(ids, list)
                    or not all(type(i) is int and i >= 0 for i in ids)
                    or item["status"] not in STATE_STATUSES
                    or type(item["called"]) is not bool
                ):
                    raise ValueError("wrong entry values")
                entries.append(_Entry(item["seq"], tuple(ids), item["status"], item["called"]))
            seqs = [entry.seq for entry in entries]
            if seqs != sorted(set(seqs)) or (seqs and seqs[0] < 1):
                raise ValueError("entries must have rising seq")
        except ValueError as error:
            _logger.error("feedback state for %s is unusable, not calling today: %s", day, type(error).__name__)
            return None
        return entries

    def _save_state(self, day: str, entries: list[_Entry]) -> None:
        write_json_file(
            self.paths.state_file(day),
            {
                "format": STATE_FORMAT,
                "format_version": STATE_FORMAT_VERSION,
                "day": day,
                "entries": [
                    {"seq": e.seq, "update_ids": list(e.update_ids), "status": e.status, "called": e.called}
                    for e in entries
                ],
            },
        )


def _next_seq(entries: list[_Entry]) -> int:
    return max((entry.seq for entry in entries), default=0) + 1
