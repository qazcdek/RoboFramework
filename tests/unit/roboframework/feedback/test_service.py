"""피드백 서비스와 피드백 폴더 파일의 단위 테스트. 실제 LLM과 텔레그램을 부르지 않는다(가짜 LLM).

@doc: knowledge/semantic/design/EngineFeedback.md#137-테스트
"""

import datetime as dt
import json
import logging
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from roboframework.feedback import (
    FeedbackContext,
    FeedbackFileError,
    FeedbackPaths,
    InboxText,
    Interpreted,
    PlanOrder,
    build_messages,
    masked_for,
    read_context,
    read_inbox,
    read_interpreted,
    response_schema,
    write_context,
    write_inbox,
    write_interpreted,
)
from roboframework.feedback import cli as feedback_cli
from roboframework.feedback import service as feedback_service
from roboframework.feedback.files import (
    FEEDBACK_TEXT_LIMIT,
    INBOX_MAX_BYTES,
    interpreted_record,
    read_interpreted_file,
)
from roboframework.feedback.service import (
    FEEDBACK_CALLS_LIMIT,
    FEEDBACK_LLM_TIMEOUT,
    FEEDBACK_LLM_TOTAL_TIMEOUT,
    FEEDBACK_MAX_OUTPUT_TOKENS,
    FeedbackService,
    failure_kind,
)
from roboframework.llm import Completion, LLMClient, LLMError, Usage

DAY = "2026-12-28"
NOW = dt.datetime(2026, 12, 28, 8, 20, tzinfo=dt.timezone(dt.timedelta(hours=9)))
ORDERS = (
    PlanOrder("o1", "000660", "SK하이닉스", "sell"),
    PlanOrder("o2", "035720", "카카오", "buy"),
    PlanOrder("o3", "005930", "삼성전자", "buy"),
)
SECRET = "jane@example.com"


def _answer(changes=(), not_understood=(), refused=()) -> str:
    return json.dumps({
        "format": "roboframework.feedback-change", "format_version": 1,
        "changes": list(changes), "not_understood": list(not_understood), "refused": list(refused),
    }, ensure_ascii=False)


class FakeLLM(LLMClient):
    """정해진 답이나 예외를 돌려주고 받은 것을 적어 두는 가짜 LLM.

    @doc: knowledge/semantic/design/EngineFeedback.md#137-테스트
    """

    model = "fake-model"

    def __init__(self, replies, on_call=None) -> None:
        self.replies = list(replies)
        self.calls: list[tuple] = []
        self.on_call = on_call

    def _complete(self, messages, max_output_tokens, options):
        self.calls.append((messages, max_output_tokens, options))
        if self.on_call is not None:
            self.on_call(len(self.calls))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        return Completion(text=reply, usage=Usage(input_tokens=100, output_tokens=20), model=self.model)


@pytest.fixture
def paths(tmp_path: Path) -> FeedbackPaths:
    """임시 폴더의 피드백 폴더.

    @doc: knowledge/semantic/design/EngineFeedback.md#137-테스트
    """
    return FeedbackPaths(tmp_path / "feedback")


def _context(paths: FeedbackPaths, day: str = DAY) -> None:
    write_context(paths, FeedbackContext(day=day, orders=ORDERS))


def _text(paths: FeedbackPaths, update_id: int, text: str, day: str = DAY, sent_at: dt.datetime | None = None) -> None:
    # 기본은 조용한 시간(10초)이 지난 글이다.
    when = NOW - dt.timedelta(seconds=30) if sent_at is None else sent_at
    write_inbox(paths, InboxText(day=day, update_id=update_id, message_id=update_id + 1000, sent_at=when, text=text))


def _service(paths: FeedbackPaths, llm: FakeLLM, now: dt.datetime = NOW) -> FeedbackService:
    return FeedbackService(paths, llm_factory=lambda: llm, clock=lambda: now)


def test_reads_all_texts_masks_and_writes_only_interpreted(paths: FeedbackPaths) -> None:
    """그날 글 모두를 가려 함께 보내고, 검사를 지난 변경을 `interpreted/`에만 권한 600으로 쓴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
    """
    _context(paths)
    _text(paths, 11, "카카오는 빼줘")
    _text(paths, 12, f"삼성전자는 5주만, 결과는 {SECRET} 로")
    llm = FakeLLM([_answer([{"op": "drop", "ref": "o2"}, {"op": "cap_quantity", "ref": "o3", "max_quantity": 5}],
                           not_understood=[SECRET])])
    before = {p: p.stat().st_mtime_ns for p in paths.root.rglob("*") if p.is_file()}
    written = _service(paths, llm).run_once()
    assert len(llm.calls) == 1
    messages, max_tokens, options = llm.calls[0]
    texts = ["카카오는 빼줘", f"삼성전자는 5주만, 결과는 {SECRET} 로"]
    assert tuple(messages) == build_messages(ORDERS, masked_for(ORDERS, texts))
    assert SECRET not in messages[1].content
    assert max_tokens == FEEDBACK_MAX_OUTPUT_TOKENS
    assert options.timeout_seconds == FEEDBACK_LLM_TIMEOUT
    assert options.total_timeout_seconds == FEEDBACK_LLM_TOTAL_TIMEOUT
    assert json.loads(options.response_schema_json) == response_schema(ORDERS)
    (result,) = written
    assert result.status == "ok" and result.update_ids == (11, 12) and result.seq == 1
    # 인용이 원문(가리기 전)에만 있으면 버린다: parse_answer가 가린 글로 대어 본다.
    assert result.not_understood == () and result.dropped_quotes == 1
    path = paths.interpreted_file(DAY, 1)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    raw = path.read_text(encoding="utf-8")
    assert "카카오는 빼줘" not in raw and SECRET not in raw
    assert read_interpreted(paths, DAY) == (result,)
    # 다른 폴더는 건드리지 않는다.
    after = {p: p.stat().st_mtime_ns for p in paths.root.rglob("*") if p.is_file() and paths.interpreted_dir not in p.parents}
    assert after == before


def test_same_update_id_is_called_once(paths: FeedbackPaths) -> None:
    """같은 글로는 한 번만 부르고, 같은 update_id를 다시 써도 다시 부르지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
    """
    _context(paths)
    _text(paths, 11, "카카오는 빼줘")
    llm = FakeLLM([_answer([{"op": "drop", "ref": "o2"}])])
    service = _service(paths, llm)
    service.run_once()
    _text(paths, 11, "카카오는 빼줘")
    assert service.run_once() == () and service.run_once() == ()
    assert len(llm.calls) == 1


def test_new_text_during_call_discards_and_reinterprets_all(paths: FeedbackPaths) -> None:
    """해석하는 동안 새 글이 오면 그 답을 버리고 모든 글로 다시 해석한다. 결과는 하나다.

    @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
    """
    _context(paths)
    _text(paths, 11, "카카오는 빼줘")

    def arrive(n: int) -> None:
        if n == 1:
            _text(paths, 12, "삼성전자도 빼줘")

    llm = FakeLLM([_answer([{"op": "drop", "ref": "o2"}]),
                   _answer([{"op": "drop", "ref": "o2"}, {"op": "drop", "ref": "o3"}])], on_call=arrive)
    (result,) = _service(paths, llm).run_once()
    assert len(llm.calls) == 2
    assert "삼성전자도" in llm.calls[1][0][1].content
    assert result.update_ids == (11, 12) and result.seq == 2 and len(result.changes) == 2
    assert not paths.interpreted_file(DAY, 1).exists()


@pytest.mark.parametrize(
    ("reply", "kind"),
    [
        (LLMError("budget gone secret-detail", kind="budget"), "budget"),
        (LLMError("ledger broken secret-detail", kind="ledger"), "ledger"),
        (LLMError("net secret-detail", kind="network"), "network"),
        (LLMError("blocked secret-detail", kind="blocked"), "blocked"),
        (LLMError("400 secret-detail", kind="bad_request"), "bad_request"),
        (LLMError("auth secret-detail", kind="auth"), "error"),
        (LLMError("slow secret-detail", kind="network", cause="timeout"), "timeout"),
        (TimeoutError("secret-detail"), "timeout"),
        (RuntimeError("secret-detail"), "error"),
        ("not json secret-detail", "malformed"),
        ("```json\n" + _answer() + "\n```", "malformed"),
        (_answer([{"op": "drop", "ref": "o1"}]), "malformed"),
    ],
)
def test_failures_become_short_failure_files(paths: FeedbackPaths, caplog, reply, kind: str) -> None:
    """LLM의 실패와 틀린 답은 짧은 종류의 실패 파일이 되고, 예외의 글과 사용자 글은 로그에 남지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#134-실패의-종류
    """
    _context(paths)
    _text(paths, 11, "카카오는 빼줘 010-1234-5678")
    caplog.set_level(logging.DEBUG)
    (result,) = _service(paths, FakeLLM([reply])).run_once()
    assert result.status == "failed" and result.kind == kind
    assert json.loads(paths.interpreted_file(DAY, 1).read_text()) == interpreted_record(result)
    assert "secret-detail" not in caplog.text and "카카오" not in caplog.text and "010" not in caplog.text
    assert failure_kind(reply) == kind if isinstance(reply, BaseException) else True


def test_calls_never_exceed_daily_limit(paths: FeedbackPaths) -> None:
    """하루에 부르는 수는 FEEDBACK_CALLS_LIMIT를 넘지 않고, 넘으면 부르지 않고 call_limit로 남긴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
    """
    _context(paths)
    llm = FakeLLM([_answer()])
    service = _service(paths, llm)
    for n in range(FEEDBACK_CALLS_LIMIT + 3):
        _text(paths, 100 + n, f"카카오 빼 {n}")
        service.run_once()
    assert len(llm.calls) == FEEDBACK_CALLS_LIMIT
    kinds = [item.kind for item in read_interpreted(paths, DAY)]
    assert kinds[FEEDBACK_CALLS_LIMIT:] == ["call_limit"] * 3


def test_crash_after_call_before_write_does_not_call_again(paths: FeedbackPaths) -> None:
    """부른 뒤 결과를 쓰기 전에 죽으면, 다시 켜졌을 때 같은 글을 부르지 않고 interrupted로 남긴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
    """
    _context(paths)
    _text(paths, 11, "카카오는 빼줘")
    dying = FakeLLM([SystemExit(1)])
    with pytest.raises(SystemExit):
        _service(paths, dying).run_once()
    llm = FakeLLM([_answer()])
    (result,) = _service(paths, llm).run_once()
    assert llm.calls == [] and result.kind == "interrupted" and result.update_ids == (11,)
    assert _service(paths, llm).run_once() == () and llm.calls == []
    # 새 글이 오면 모두로 다시 부른다.
    _text(paths, 12, "삼성전자도")
    (again,) = _service(paths, llm).run_once()
    assert len(llm.calls) == 1 and again.update_ids == (11, 12) and again.seq == 2


def test_crash_after_write_before_state_and_lost_state(paths: FeedbackPaths) -> None:
    """결과를 쓴 뒤 상태를 적기 전에 죽거나 상태를 잃어도 다시 부르지 않는다. 깨진 상태면 그날 부르지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
    """
    _context(paths)
    _text(paths, 11, "카카오는 빼줘")
    llm = FakeLLM([_answer()])
    _service(paths, llm).run_once()
    paths.state_file(DAY).unlink()
    assert _service(paths, llm).run_once() == () and len(llm.calls) == 1
    paths.state_file(DAY).parent.mkdir(parents=True, exist_ok=True)
    paths.state_file(DAY).write_text("{broken")
    _text(paths, 12, "삼성전자도")
    assert _service(paths, llm).run_once() == () and len(llm.calls) == 1


def test_past_day_texts_and_missing_folders(paths: FeedbackPaths, tmp_path: Path) -> None:
    """그날이 지난 글은 부르지 않고, 폴더가 없거나 목록이 아직 없어도 죽지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
    """
    llm = FakeLLM([_answer()])
    assert _service(paths, llm).run_once() == ()
    _context(paths, "2026-12-24")
    _text(paths, 5, "카카오는 빼줘", day="2026-12-24")
    assert _service(paths, llm).run_once() == ()
    _text(paths, 11, "카카오는 빼줘")
    assert _service(paths, llm).run_once() == ()  # 그날 목록이 아직 없음
    assert llm.calls == []
    _context(paths)
    assert len(_service(paths, llm).run_once()) == 1


def test_bad_files_are_skipped_and_context_or_length_fail_without_call(paths: FeedbackPaths) -> None:
    """심볼릭 링크, 너무 큰 파일, 모양이 틀린 받은 글은 건너뛰고, 틀린 목록과 너무 긴 글은 부르지 않고 실패다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    paths.inbox_dir.mkdir(parents=True)
    target = paths.root / "outside.json"
    target.write_text("{}")
    (paths.inbox_dir / f"{DAY}-1.json").symlink_to(target)
    (paths.inbox_dir / f"{DAY}-2.json").write_text("x" * (INBOX_MAX_BYTES + 1))
    (paths.inbox_dir / f"{DAY}-3.json").write_text('{"format": 1}')
    _text(paths, 4, "카카오는 빼줘")
    (paths.inbox_dir / f"{DAY}-5.json").write_text((paths.inbox_dir / f"{DAY}-4.json").read_text())
    assert [t.update_id for t in read_inbox(paths, DAY)] == [4]
    paths.context_dir.mkdir(parents=True)
    paths.context_file(DAY).write_text('{"format": "roboframework.feedback-context"}')
    llm = FakeLLM([_answer()])
    (bad,) = _service(paths, llm).run_once()
    assert bad.kind == "context" and llm.calls == []
    with pytest.raises(FeedbackFileError):
        read_context(paths, DAY)
    _context(paths)
    for n in range(3):
        _text(paths, 10 + n, "가" * FEEDBACK_TEXT_LIMIT)
    (long,) = _service(paths, llm).run_once()
    assert long.kind == "too_long" and llm.calls == []


def test_default_llm_is_create_llm_feedback_paid(paths: FeedbackPaths, monkeypatch) -> None:
    """기본 LLM은 create_llm("feedback") 하나다(등급은 기본인 유료).

    @doc: knowledge/semantic/design/EngineFeedback.md#133-llm-부르기
    """
    seen = []
    llm = FakeLLM([_answer()])
    monkeypatch.setattr(feedback_service, "create_llm", lambda *a, **k: seen.append((a, k)) or llm)
    _context(paths)
    _text(paths, 11, "카카오는 빼줘")
    FeedbackService(paths, clock=lambda: NOW).run_once()
    assert seen == [(("feedback",), {})] and len(llm.calls) == 1


def test_file_shapes_round_trip_and_reject_wrong() -> None:
    """파일마다의 모양: 쓴 것을 그대로 읽고, 판·칸·이름이 틀리면 버린다.

    @doc: knowledge/semantic/design/EngineFeedback.md#131-파일의-모양
    """
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        paths = FeedbackPaths(Path(folder))
        _context(paths)
        assert read_context(paths, DAY) == FeedbackContext(DAY, ORDERS)
        _text(paths, 7, "카카오는 빼줘")
        assert read_inbox(paths, DAY)[0].text == "카카오는 빼줘"
        failed = Interpreted.failed(DAY, 3, [9, 7], "budget")
        write_interpreted(paths, failed)
        assert read_interpreted_file(paths.interpreted_file(DAY, 3)) == failed
        record = interpreted_record(failed)
        for broken in ({**record, "format_version": 2}, {**record, "kind": "other"}, {**record, "extra": 1},
                       {**record, "seq": 4}, {**record, "update_ids": [9, 7]}):
            paths.interpreted_file(DAY, 3).write_text(json.dumps(broken))
            with pytest.raises(FeedbackFileError):
                read_interpreted_file(paths.interpreted_file(DAY, 3))
        assert read_interpreted(paths, DAY) == ()
    with pytest.raises(ValueError):
        InboxText(DAY, 1, 1, NOW, "가" * (FEEDBACK_TEXT_LIMIT + 1))
    with pytest.raises(ValueError):
        FeedbackContext(DAY, (PlanOrder("o1", "005930", None, "buy"), PlanOrder("o1", "000660", None, "buy")))


def test_service_does_not_import_order_path() -> None:
    """피드백 서비스와 명령줄은 broker·trading·risk를 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
    """
    code = (
        "import sys, roboframework.feedback.service, roboframework.feedback.cli, roboframework.feedback.__main__\n"
        "bad = [m for m in sys.modules if m.split('.')[:2] in "
        "(['roboframework','broker'], ['roboframework','trading'], ['roboframework','risk'])]\n"
        "print(bad)\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]"


def test_cli_heartbeat_healthcheck_and_lock(paths: FeedbackPaths, tmp_path: Path) -> None:
    """run은 heartbeat를 쓰고 stop에서 0으로 끝나며, healthcheck는 heartbeat로 본다. 같은 폴더를 둘이 쓰면 3이다.

    @doc: knowledge/semantic/design/EngineFeedback.md#136-실행과-살아-있음
    """
    beat = tmp_path / "heartbeat"
    env = {"ROBOFRAMEWORK_HEARTBEAT_FILE": str(beat), "ROBOFRAMEWORK_HEARTBEAT_INTERVAL": "0.05",
           "ROBOFRAMEWORK_FEEDBACK_DIR": str(paths.root)}
    assert feedback_cli.main(["healthcheck"], environ=env) == 1
    stop = threading.Event()
    timer = threading.Timer(0.3, stop.set)
    timer.start()
    service = _service(paths, FakeLLM([_answer()]))
    assert feedback_cli.main(["run"], environ=env, stop=stop, service=service) == 0
    assert beat.exists()
    os.utime(beat)
    beat.write_text(dt.datetime.now(dt.UTC).isoformat())
    assert feedback_cli.main(["healthcheck"], environ=env) == 0
    assert feedback_cli.main(["run"], environ={**env, "ROBOFRAMEWORK_FEEDBACK_DIR": "relative"},
                             stop=threading.Event()) == 2
    # 다른 서비스가 잠금을 쥐고 있으면 3.
    holder_stop = threading.Event()
    holder = threading.Thread(target=_service(paths, FakeLLM([_answer()])).serve, args=(holder_stop,),
                              kwargs={"poll_seconds": 0.01})
    holder.start()
    try:
        for _ in range(100):
            if (paths.state_dir / "service.lock").exists():
                break
            threading.Event().wait(0.01)
        threading.Event().wait(0.1)
        second = threading.Event()
        assert feedback_cli.main(["run"], environ=env, stop=second, service=service) == 3
    finally:
        holder_stop.set()
        holder.join()


def test_texts_sent_in_a_row_are_gathered_into_one_call(paths: FeedbackPaths) -> None:
    """8개를 3초마다 보내도 마지막 글 뒤 10초 조용해질 때 한 번 부르고 ok를 받는다. 계속 오면 첫 글에서 1분 뒤에 부른다.

    @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
    """
    _context(paths)
    start = NOW
    clock = {"now": start}
    llm = FakeLLM([_answer([{"op": "drop", "ref": "o2"}])])
    service = FeedbackService(paths, llm_factory=lambda: llm, clock=lambda: clock["now"])
    results = []
    for n in range(8):
        clock["now"] = start + dt.timedelta(seconds=3 * n)
        _text(paths, 20 + n, f"카카오 빼 {n}", sent_at=clock["now"])
        results += service.run_once()
        clock["now"] += dt.timedelta(seconds=1.5)
        results += service.run_once()
    assert llm.calls == []
    clock["now"] = start + dt.timedelta(seconds=21 + 10)
    results += service.run_once()
    assert len(llm.calls) == 1 and [r.status for r in results] == ["ok"] and len(results[0].update_ids) == 8

    # 계속 오면(조용한 때가 없음) 첫 글에서 60초 뒤에 부른다.
    llm2 = FakeLLM([_answer()])
    other = FeedbackPaths(paths.root.parent / "other")
    _context(other)
    clock["now"] = start
    service2 = FeedbackService(other, llm_factory=lambda: llm2, clock=lambda: clock["now"])
    for n in range(25):
        clock["now"] = start + dt.timedelta(seconds=3 * n)
        _text(other, 50 + n, f"빼 {n}", sent_at=clock["now"])
        service2.run_once()
        if llm2.calls:
            break
    assert len(llm2.calls) == 1 and clock["now"] - start == dt.timedelta(seconds=60)


def test_cutoff_stops_waiting_and_future_sent_at_is_bounded(paths: FeedbackPaths) -> None:
    """글을 바꿀 수 있는 끝 시각에 이르면 기다리지 않고 부른다. 보낸 시각이 앞서 있어도 서비스가 본 때로 센다.

    @doc: knowledge/semantic/design/EngineFeedback.md#132-서비스의-한-바퀴
    """
    write_context(paths, FeedbackContext(day=DAY, orders=ORDERS, cutoff_at=NOW + dt.timedelta(seconds=2)))
    clock = {"now": NOW}
    llm = FakeLLM([_answer()])
    service = FeedbackService(paths, llm_factory=lambda: llm, clock=lambda: clock["now"])
    _text(paths, 1, "카카오 빼", sent_at=NOW + dt.timedelta(hours=1))
    assert service.run_once() == ()
    clock["now"] = NOW + dt.timedelta(seconds=2)
    assert len(service.run_once()) == 1 and len(llm.calls) == 1
    assert read_context(paths, DAY).cutoff_at == NOW + dt.timedelta(seconds=2)


def test_skipped_files_are_logged_and_text_not_in_repr(paths: FeedbackPaths, caplog) -> None:
    """읽지 못해 건너뛴 받은 글의 수를 로그에 적고, InboxText의 repr에는 글이 없다.

    @doc: knowledge/semantic/design/EngineFeedback.md#134-실패의-종류
    """
    caplog.set_level(logging.INFO)
    _context(paths)
    _text(paths, 1, "비밀스러운 글")
    (paths.inbox_dir / f"{DAY}-2.json").write_text("{broken")
    (paths.inbox_dir / f"{DAY}-x.json").write_text("{}")
    _service(paths, FakeLLM([_answer()])).run_once()
    assert "skipped 2 unreadable inbox files" in caplog.text
    item = read_inbox(paths, DAY)[0]
    assert "비밀스러운" not in repr(item) and "비밀스러운" not in caplog.text


def test_too_many_texts_fail_without_call(paths: FeedbackPaths, monkeypatch) -> None:
    """하루 글이 INBOX_MAX_FILES를 넘으면 말없이 묻지 않고 too_many로 남기고 그날은 더 부르지 않는다.

    @doc: knowledge/semantic/design/EngineFeedback.md#134-실패의-종류
    """
    from roboframework.feedback import files

    monkeypatch.setattr(files, "INBOX_MAX_FILES", 3)
    _context(paths)
    for n in range(4):
        _text(paths, 9 + n, "빼")
    llm = FakeLLM([_answer()])
    (result,) = _service(paths, llm).run_once()
    assert result.kind == "too_many" and result.update_ids == (9, 10, 11) and llm.calls == []
    _text(paths, 99, "또")
    assert _service(paths, llm).run_once() == () and llm.calls == []


def test_leftover_temp_files_are_removed_on_start(paths: FeedbackPaths) -> None:
    """켤 때 해석 결과와 상태 폴더에 남은 `.tmp-*.part`를 지운다. 다른 파일은 그대로다.

    @doc: knowledge/semantic/design/EngineFeedback.md#135-다시-켜질-때
    """
    paths.state_dir.mkdir(parents=True)
    left = [paths.interpreted_dir / ".tmp-abc.part", paths.state_dir / ".tmp-def.part"]
    for path in left:
        path.write_text("half")
    keep = paths.interpreted_dir / "note.txt"
    keep.write_text("x")
    stop = threading.Event()
    stop.set()
    _service(paths, FakeLLM([_answer()])).serve(stop)
    assert not any(path.exists() for path in left) and keep.exists()


def _ok_result(paths: FeedbackPaths, answer: str, texts: list[str]) -> tuple[Interpreted, FeedbackContext]:
    _context(paths)
    for n, text in enumerate(texts):
        _text(paths, 30 + n, text)
    (result,) = _service(paths, FakeLLM([answer])).run_once()
    return result, read_context(paths, DAY)


def test_recheck_accepts_the_service_result_and_rejects_any_mismatch(paths: FeedbackPaths) -> None:
    """다시 검사: 서비스의 결과는 지나고, 목록·update_id·ref·op·수·인용·masked가 하나라도 어긋나면 ChangeError다.

    @doc: knowledge/semantic/design/EngineFeedback.md#138-다시-검사
    """
    from dataclasses import replace
    from decimal import Decimal

    from roboframework.feedback import Change, ChangeError, Refusal, context_sha256, recheck_interpreted

    texts = ["카카오는 빼고 SK하이닉스는 팔지 마", f"{SECRET} 어제처럼"]
    answer = _answer([{"op": "drop", "ref": "o2"}],
                     not_understood=["어제처럼"], refused=[{"kind": "keep_holding", "quote": "SK하이닉스는 팔지 마"}])
    result, context = _ok_result(paths, answer, texts)
    inbox = read_inbox(paths, DAY)
    assert result.context_sha256 == context_sha256(context) and result.masked
    checked = recheck_interpreted(result, context=context, texts=list(reversed(inbox)))
    assert checked.changes == result.changes and checked.masked and checked.refused == result.refused
    other = FeedbackContext(DAY, ORDERS[:2])
    wrong = [
        (replace(result, context_sha256="0" * 64), context, inbox),
        (result, other, inbox),
        (result, context, inbox[:1]),
        (replace(result, changes=(Change("drop", "o1"),)), context, inbox),
        (replace(result, changes=(Change("drop", "o9"),)), context, inbox),
        (replace(result, changes=tuple(Change("drop", "o2") for _ in range(30))), context, inbox),
        (replace(result, not_understood=(SECRET,)), context, inbox),
        (replace(result, refused=(Refusal("increase", "지어낸 글"),)), context, inbox),
        (replace(result, masked=False), context, inbox),
        (Interpreted.failed(DAY, 9, [30, 31], "budget"), context, inbox),
    ]
    # 모양부터 틀린 결과는 만들 수도 없다(파일에서 읽으면 FeedbackFileError).
    with pytest.raises(ValueError):
        replace(result, changes=(Change("scale", "o2", keep=Decimal("1.5")),))
    with pytest.raises(ValueError):
        replace(result, changes=(Change("skip_day"), Change("drop", "o2")))
    for item, ctx, given in wrong:
        with pytest.raises((ChangeError, ValueError)):
            recheck_interpreted(item, context=ctx, texts=given)


def test_failure_text_covers_every_kind() -> None:
    """모든 실패 종류와 매매 서비스의 까닭에 사용자에게 보일 글이 있고, 더 못 바꾸는 종류는 그렇다고 말한다.

    @doc: knowledge/semantic/design/EngineFeedback.md#127-버튼-메시지
    """
    from roboframework.feedback import MaskedText, confirm_original_message
    from roboframework.feedback.files import FAILURE_KINDS
    from roboframework.feedback.message import FAILURE_TEXT

    assert set(FAILURE_TEXT) == set(FAILURE_KINDS) | {
        "no_service", "dry_run_failed", "recheck_failed", "revision_limit", "not_read"}
    for kind in ("too_long", "call_limit", "too_many", "revision_limit"):
        assert "오늘은 글로 더 바꿀 수 없어요" in FAILURE_TEXT[kind]
    for kind in FAILURE_TEXT:
        message = confirm_original_message(header="h", texts=[MaskedText("빼")], deadline="09:00", failure=kind)
        assert FAILURE_TEXT[kind] in message
    with pytest.raises(ValueError):
        confirm_original_message(header="h", texts=[MaskedText("빼")], deadline="09:00", failure="nope")


def test_text_after_two_hundred_interpreted_is_not_buried(paths: FeedbackPaths, monkeypatch) -> None:
    """앞의 글을 모두 해석한 뒤 한도를 넘는 글이 오면 covered 검사에 묻히지 않고 too_many를 한 번 쓴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#134-실패의-종류
    """
    from roboframework.feedback import files

    monkeypatch.setattr(files, "INBOX_MAX_FILES", 3)
    _context(paths)
    for n in range(3):
        _text(paths, 9 + n, "빼")
    llm = FakeLLM([_answer()])
    service = _service(paths, llm)
    (first,) = service.run_once()
    assert first.status == "ok" and len(llm.calls) == 1
    _text(paths, 20, "또 빼")
    (late,) = service.run_once()
    assert late.kind == "too_many" and late.seq == 2 and len(llm.calls) == 1
    _text(paths, 21, "또또")
    assert service.run_once() == () and _service(paths, llm).run_once() == () and len(llm.calls) == 1
