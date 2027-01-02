"""매매 서비스의 회원 로그인 확인: `check-session --json`을 부르고 결과를 적고 필요할 때만 알린다.

다시 로그인하는 일은 주문 명령이 한다. 여기서는 부르고, 상태 파일에 남기고, 저절로 고치지 못한
까닭을 하루 한 번 텔레그램 보낼 함에 둔다. 이메일, 비밀번호, 토큰은 다루지 않는다.

@doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
"""

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

from roboframework.market import Market
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.runner import LOGGER_NAME

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

SESSION_CHECK_TIMEOUT = 60.0
MORNING_CHECK_TIME = time(7, 40)
MORNING = "morning"
BEFORE_SYNC = "before_sync"
# 멈춤 신호에 끊긴 확인. 한 것으로 세지 않고 적지도 않는다.
STOPPED = "stopped"
# 사람의 일을 알릴 때 더하는 줄.
LATER_UPLOAD = "고친 뒤 다음 거래일에 함께 올린다."

KNOWN = frozenset(
    {
        "ok",
        "renewed",
        "signed_in_again",
        "signed_out_by_user",
        "needs_password",
        "wrong_password",
        "other_user",
        "unreachable",
        "not_configured",
    }
)
# 사람이 해야 하는 것. 올리기 전이면 sync를 부르지 않는다.
HUMAN = frozenset({"needs_password", "wrong_password", "other_user", "signed_out_by_user"})
# 하루 한 번 알리는 것.
TOLD_AT_ONCE = frozenset({"needs_password", "wrong_password", "other_user"})
# 이틀 이어지면 알리는 것.
STREAK = frozenset({"unreachable", "timeout", "check_failed"})

LABELS = {
    "ok": "정상",
    "renewed": "정상",
    "signed_in_again": "다시 로그인함",
    "needs_password": "사람이 할 일: 저장된 비밀번호가 없음",
    "wrong_password": "사람이 할 일: 저장된 비밀번호가 틀림",
    "other_user": "사람이 할 일: 다른 회원의 계정",
    "signed_out_by_user": "사람이 로그아웃함(다시 로그인할 때까지 올리지 않음)",
    "unreachable": "서버에 닿지 않음",
    "not_configured": "회원 설정이 없음",
    "timeout": "확인이 시간 안에 끝나지 않음",
    "check_failed": "확인하지 못함",
    "unsupported": "확인 명령이 없는 옛 판",
}
PASSWORD_COMMANDS = (
    "uv run python -m roboframework.secrets set SUPABASE_EMAIL; "
    "uv run python -m roboframework.secrets set SUPABASE_PASSWORD; "
    "그다음 매매용 키 파일을 다시 나누고 매매 컨테이너를 다시 띄운다(Deploy.md 13.9)."
)
NOTICES = {
    "needs_password": (
        "로그인이 풀렸는데 저장된 비밀번호가 없어 저절로 다시 로그인하지 못했다",
        "할 일: 서버에서 다시 로그인하거나(Deploy.md 13.8의 sign-in 명령) 비밀번호를 넣는다. "
        + PASSWORD_COMMANDS,
    ),
    "wrong_password": (
        "저장된 비밀번호가 틀려 다시 로그인하지 못했다. 비밀번호가 바뀔 때까지 다시 하지 않는다",
        "할 일: 'uv run python -m roboframework.secrets set SUPABASE_PASSWORD'로 고치고 "
        "매매용 키 파일을 다시 나눈다(Deploy.md 13.9). 또는 서버에서 다시 로그인한다.",
    ),
    "other_user": (
        "저장된 회원이 이 계좌 폴더의 주인과 달라 세션을 바꾸지 않았다",
        "할 일: 계좌 주인의 이메일과 비밀번호를 넣거나 주인으로 다시 로그인한다(Deploy.md 13.8).",
    ),
    "unreachable": (
        "이틀째 서버에 닿지 않거나 확인하지 못했다",
        "할 일: 네트워크와 SUPABASE_URL을 보고, 매매 서비스의 로그에서 check-session의 오류를 본다.",
    ),
}


def classify(result: CommandResult) -> str:
    """명령의 결과를 상태 이름 하나로 바꾼다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    if result.code is None:
        return "timeout"
    try:
        data = json.loads(result.stdout)
    except (json.JSONDecodeError, ValueError):
        data = None
    status = data.get("status") if isinstance(data, dict) else None
    if isinstance(status, str) and status in KNOWN:
        return status
    if "invalid choice" in result.stderr:
        return "unsupported"
    return "check_failed"


class SessionStore:
    """`<계좌 폴더>/service/session.json`. 깨졌으면 빈 것으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """

    def __init__(self, trading_dir: Path) -> None:
        self.path = Path(trading_dir) / "service" / "session.json"

    def read(self) -> dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    def write(self, record: dict[str, Any]) -> None:
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".session-")
        try:
            os.chmod(temporary, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                stream.write(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
            os.replace(temporary, self.path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


class SessionCheck:
    """`check-session --json`을 부르고 적고 알린다. 예외를 밖으로 내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """

    def __init__(
        self,
        trading_dir: Path,
        run_module: RunModule,
        post: Callable[[str], None],
        clock: Callable[[], datetime],
        stop: threading.Event | None = None,
    ) -> None:
        self._store = SessionStore(trading_dir)
        self._run_module = run_module
        self._post = post
        self._clock = clock
        self._stop = stop
        # 상태 파일을 쓰지 못해도 되풀이하지 않으려고 메모리에도 기억한다(13.9).
        self._morning_day: str | None = None
        self._told: dict[str, str] = {}

    def morning_done(self, day: date) -> bool:
        """그날 아침 확인을 이미 했는지. 메모리와 상태 파일 가운데 하나에 있으면 했다."""
        if self._morning_day == day.isoformat():
            return True
        return self._store.read().get(MORNING) == day.isoformat()

    def mark_morning(self, day: date) -> None:
        """그날 아침 확인을 한 것으로 메모리에 기억한다."""
        self._morning_day = day.isoformat()

    def check(self, slot: str) -> str:
        """한 번 확인하고 상태 이름을 돌려준다. 멈춤 신호에 끊기면 STOPPED, 다른 실패는 check_failed다."""
        try:
            return self._check(slot)
        except Exception as error:  # noqa: BLE001 - 이 확인이 매매를 멈추면 안 된다(13.9).
            _LOG.warning("the session check failed: %s", type(error).__name__)
            return "check_failed"

    def _check(self, slot: str) -> str:
        result = self._run_module(
            "roboframework.trading", ["check-session", "--json"], SESSION_CHECK_TIMEOUT, True
        )
        if result.code is None and self._stop is not None and self._stop.is_set():
            _LOG.info("the session check (%s) was stopped", slot)
            return STOPPED
        status = classify(result)
        now = self._clock().astimezone(_KST)
        today = now.date().isoformat()
        record = self._store.read()
        stored = record.get("told") if isinstance(record.get("told"), dict) else {}
        told = {**stored, **self._told}
        record.update(checked_at=now.isoformat(), status=status, slot=slot)
        if slot == MORNING:
            record[MORNING] = today
            self._morning_day = today
        # 표준 오류는 적지 않는다. 상태 이름과 종료 코드만 적는다(13.9).
        if status == "unsupported":
            _LOG.warning("check-session is not in this version of the trading command")
        elif status in STREAK:
            _LOG.warning("session check: %s (exit code %s)", status, result.code)
        else:
            _LOG.info("session check: %s (exit code %s)", status, result.code)
        notice: str | None = None
        if status in STREAK:
            since = record.get("unreachable_since") or today
            record["unreachable_since"] = since
            if since < today and told.get("unreachable") != today:
                notice = "unreachable"
        else:
            record["unreachable_since"] = None
            if status in TOLD_AT_ONCE and told.get(status) != today:
                notice = status
        if notice is not None:
            told = {**told, notice: today}
            self._told[notice] = today
        record["told"] = told
        try:
            self._store.write(record)
        except OSError as error:
            _LOG.warning("cannot write the session state: %s", type(error).__name__)
        if notice is not None:
            reason, action = NOTICES[notice]
            text = f"[매매] 투자 이력을 올릴 회원 계정: {reason}. 매매는 그대로 한다.\n{action}"
            if notice in TOLD_AT_ONCE:
                text += f"\n{LATER_UPLOAD}"
            self._post(text)
        return status


def status_line(trading_dir: Path) -> str:
    """상태 보기의 한 줄: `이력 올리기: <상태 글> (<날짜 시각> 확인)`.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    record = SessionStore(trading_dir).read()
    status = record.get("status")
    if not isinstance(status, str):
        return "이력 올리기: 아직 확인하지 않음"
    label = LABELS.get(status, status)
    try:
        checked = datetime.fromisoformat(str(record.get("checked_at")))
        when = f" ({checked.astimezone(_KST):%Y-%m-%d %H:%M} 확인)"
    except (TypeError, ValueError):
        when = ""
    since = record.get("unreachable_since")
    if status in STREAK and isinstance(since, str):
        when += f", {since}부터"
    return f"이력 올리기: {label}{when}"


def morning_due(local: datetime) -> bool:
    """아침 확인을 할 때가 되었는지(한국 시각).

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    return local.time() >= MORNING_CHECK_TIME
