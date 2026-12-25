"""회원 로그인 확인: 가짜 check-session으로 상태마다의 글과 알림, 하루 한 번을 본다.

@doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
"""

import json
import logging
import threading
from collections.abc import Sequence
from datetime import date, datetime, time
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.services.commands import CommandResult
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.session_check import (
    BEFORE_SYNC,
    LABELS,
    LATER_UPLOAD,
    MORNING,
    SESSION_CHECK_TIMEOUT,
    STOPPED,
    SessionCheck,
    SessionStore,
    classify,
    status_line,
)

KST = Market.KR.timezone


def _ok(status: str) -> CommandResult:
    return CommandResult(0, json.dumps({"status": status}), "")


class Checker:
    """가짜 명령과 시계로 만든 확인 하나.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """

    def __init__(self, trading_dir: Path) -> None:
        self.trading_dir = trading_dir
        self.result = _ok("ok")
        self.calls: list[tuple[str, tuple[str, ...], float, bool]] = []
        self.posts: list[str] = []
        self.now = datetime(2027, 1, 4, 7, 40, tzinfo=KST)
        self.check = SessionCheck(trading_dir, self.run, self.posts.append, lambda: self.now)

    def run(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        self.calls.append((module, tuple(args), timeout, interruptible))
        return self.result

    def on(self, day: date, status_or_result: str | CommandResult) -> str:
        self.now = datetime.combine(day, time(7, 40), KST)
        self.result = (
            _ok(status_or_result) if isinstance(status_or_result, str) else status_or_result
        )
        return self.check.check(MORNING)


@pytest.fixture
def checker(tmp_path: Path) -> Checker:
    """빈 계좌 폴더의 확인.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    return Checker(tmp_path)


@pytest.mark.parametrize(
    ("status", "label", "told"),
    [
        ("ok", "정상", False),
        ("renewed", "정상", False),
        ("signed_in_again", "다시 로그인함", False),
        ("needs_password", "사람이 할 일: 저장된 비밀번호가 없음", True),
        ("wrong_password", "사람이 할 일: 저장된 비밀번호가 틀림", True),
        ("other_user", "사람이 할 일: 다른 회원의 계정", True),
        ("signed_out_by_user", "사람이 로그아웃함", False),
        ("unreachable", "서버에 닿지 않음", False),
        ("not_configured", "회원 설정이 없음", False),
    ],
)
def test_each_status_has_a_line_and_only_human_work_is_told(
    checker: Checker, status: str, label: str, told: bool
) -> None:
    """상태마다 상태 글을 만들고, 사람이 할 일만 알린다(닿지 않음은 첫날 알리지 않음).

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    assert checker.on(date(2027, 1, 4), status) == status
    assert checker.calls == [
        ("roboframework.trading", ("check-session", "--json"), SESSION_CHECK_TIMEOUT, True)
    ]
    line = status_line(checker.trading_dir)
    assert line.startswith(f"이력 올리기: {label}") and "(2027-01-04 07:40 확인)" in line
    assert bool(checker.posts) is told
    if told:
        assert checker.posts[0].startswith("[매매] 투자 이력을 올릴 회원 계정: ")
        assert "매매는 그대로 한다" in checker.posts[0] and "할 일:" in checker.posts[0]
        assert checker.posts[0].endswith(LATER_UPLOAD)


def test_same_reason_is_told_once_a_day(checker: Checker) -> None:
    """같은 까닭은 하루 한 번만 알리고 다음 날 다시 알린다. 까닭이 바뀌면 그날도 알린다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    day = date(2027, 1, 4)
    checker.on(day, "needs_password")
    checker.check.check(BEFORE_SYNC)
    assert len(checker.posts) == 1
    checker.on(day, "wrong_password")
    assert len(checker.posts) == 2
    checker.on(date(2027, 1, 5), "wrong_password")
    assert len(checker.posts) == 3
    # 다시 켜도(새 객체) 상태 파일로 기억한다.
    again = SessionCheck(checker.trading_dir, checker.run, checker.posts.append, lambda: checker.now)
    again.check(BEFORE_SYNC)
    assert len(checker.posts) == 3


def test_unreachable_is_told_on_the_second_day(checker: Checker) -> None:
    """닿지 않음과 시간 초과는 다른 날 이어질 때 하루 한 번 알리고, 정상이 되면 다시 센다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    checker.on(date(2027, 1, 4), "unreachable")
    checker.on(date(2027, 1, 4), CommandResult(None, "", ""))
    assert checker.posts == []
    assert checker.on(date(2027, 1, 5), CommandResult(None, "", "")) == "timeout"
    assert len(checker.posts) == 1 and "이틀째" in checker.posts[0]
    checker.on(date(2027, 1, 5), "unreachable")
    assert len(checker.posts) == 1
    assert "2027-01-04부터" in status_line(checker.trading_dir)
    checker.on(date(2027, 1, 6), "ok")
    checker.on(date(2027, 1, 7), "unreachable")
    assert len(checker.posts) == 1


@pytest.mark.parametrize(
    ("result", "status"),
    [
        (CommandResult(None, "", ""), "timeout"),
        (CommandResult(2, "", "error: argument command: invalid choice: 'check-session'\n"), "unsupported"),
        (CommandResult(1, "not json", "boom\n"), "check_failed"),
        (CommandResult(0, json.dumps({"status": "mystery"}), ""), "check_failed"),
        (CommandResult(3, json.dumps({"status": "wrong_password"}), ""), "wrong_password"),
    ],
)
def test_classify(result: CommandResult, status: str) -> None:
    """시간 초과, 명령이 없는 옛 판, 읽을 수 없는 출력, 종료 코드와 상관없이 JSON의 status.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    assert classify(result) == status


def test_old_version_is_not_told(checker: Checker) -> None:
    """명령이 없는 옛 판은 알리지 않고 상태 글로만 보인다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    old = CommandResult(2, "", "error: argument command: invalid choice: 'check-session'\n")
    for day in (date(2027, 1, 4), date(2027, 1, 5)):
        assert checker.on(day, old) == "unsupported"
    assert checker.posts == []
    assert LABELS["unsupported"] in status_line(checker.trading_dir)


def test_failure_inside_never_escapes(checker: Checker) -> None:
    """명령을 부르다 예외가 나도 밖으로 내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """

    def broken(*args: object) -> CommandResult:
        raise OSError("cannot start")

    check = SessionCheck(checker.trading_dir, broken, checker.posts.append, lambda: checker.now)
    assert check.check(MORNING) == "check_failed"


def test_store_and_line_without_record(tmp_path: Path) -> None:
    """상태 파일이 없거나 깨졌으면 아직 확인하지 않음이고, 쓴 파일은 주인만 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    assert status_line(tmp_path) == "이력 올리기: 아직 확인하지 않음"
    store = SessionStore(tmp_path)
    store.path.parent.mkdir(parents=True)
    store.path.write_text("{broken")
    assert store.read() == {}
    store.write({"status": "ok"})
    assert store.path.stat().st_mode & 0o777 == 0o600
    checker = Checker(tmp_path)
    checker.on(date(2027, 1, 4), "ok")
    assert checker.check.morning_done(date(2027, 1, 4))
    assert not checker.check.morning_done(date(2027, 1, 5))
    text = store.path.read_text()
    assert "@" not in text  # 이메일을 남기지 않는다


def test_log_keeps_only_status_code_and_exception_kind(
    checker: Checker, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """로그에는 상태 이름, 종료 코드, 예외의 종류만 남고 표준 오류와 예외의 글은 남지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    monkeypatch.setattr(logging.getLogger(LOGGER_NAME), "propagate", True)
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    secret = "refresh-token-value-123"
    assert checker.on(date(2027, 1, 4), CommandResult(1, "not json", f"error: {secret}\n")) == "check_failed"
    assert checker.on(date(2027, 1, 4), CommandResult(0, json.dumps({"status": "ok"}), f"{secret}\n")) == "ok"

    def broken(*args: object) -> CommandResult:
        raise OSError(f"cannot start {secret}")

    check = SessionCheck(checker.trading_dir, broken, checker.posts.append, lambda: checker.now)
    assert check.check(MORNING) == "check_failed"
    text = caplog.text
    assert "check_failed (exit code 1)" in text and "ok (exit code 0)" in text and "OSError" in text
    assert secret not in text and "Traceback" not in text


def test_unwritable_state_does_not_repeat_the_check_or_the_notice(
    checker: Checker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """상태 파일을 쓰지 못해도 결과는 그대로 돌려주고, 그날 한 아침 확인과 알림을 메모리로 기억한다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """

    def refuse(self: SessionStore, record: dict[str, object]) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(SessionStore, "write", refuse)
    day = date(2027, 1, 4)
    assert checker.on(day, "needs_password") == "needs_password"
    assert checker.check.morning_done(day)
    assert checker.check.check(BEFORE_SYNC) == "needs_password"
    assert len(checker.posts) == 1
    assert not checker.check.morning_done(date(2027, 1, 5))


def test_stopped_check_is_not_counted(tmp_path: Path) -> None:
    """멈춤 신호에 끊긴 확인은 적지도 알리지도 않고, 아침 확인을 한 것으로 세지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    stop = threading.Event()
    stop.set()
    posts: list[str] = []
    now = datetime(2027, 1, 5, 7, 40, tzinfo=KST)

    def interrupted(*args: object) -> CommandResult:
        return CommandResult(None, "", "")

    check = SessionCheck(tmp_path, interrupted, posts.append, lambda: now, stop)
    assert check.check(MORNING) == STOPPED
    assert not check.morning_done(now.date())
    assert not SessionStore(tmp_path).path.exists() and posts == []
    stop.clear()
    assert check.check(MORNING) == "timeout"
    assert check.morning_done(now.date())
