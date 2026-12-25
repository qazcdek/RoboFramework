"""회원 로그인 확인을 진짜 `check-session --json`과 이어 본다. 서버는 이 컴퓨터 안의 가짜 Supabase다.

매매 서비스가 부르는 그대로(새 프로세스, ModuleRunner) 명령을 돌리고, 그 출력을 session_check가 읽는다.
키 보관소와 홈 폴더는 임시 폴더로 바꾸어 진짜 것을 읽지 않는다.

@doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
"""

import json
import os
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from roboframework.services.commands import ModuleRunner
from roboframework.services.session_check import SessionCheck, status_line

OWNER = "member-1"
STRANGER = "member-2"
EMAIL = "owner@example.com"
PASSWORD = "right-password"
NOW = datetime(2027, 1, 4, 7, 40, tzinfo=UTC)
SRC = Path(__file__).resolve().parents[4] / "src"


class FakeSupabase(ThreadingHTTPServer):
    """`/auth/v1/user`과 `/auth/v1/token`만 흉내 내는 서버.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.user_id = OWNER
        self.down = False
        self.calls: list[str] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    server: FakeSupabase

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002 - 부모의 이름
        return

    def _answer(self, status: int, body: object) -> None:
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _session(self, user_id: str) -> dict[str, object]:
        return {
            "access_token": "good-access",
            "refresh_token": "good-refresh",
            "expires_in": 3600,
            "user": {"id": user_id, "email": EMAIL, "email_confirmed_at": "2026-12-01T00:00:00+00:00"},
        }

    def do_GET(self) -> None:  # noqa: N802 - http.server의 이름
        self.server.calls.append(f"GET {self.path}")
        if self.server.down:
            return self._answer(503, {"message": "down"})
        if self.path == "/auth/v1/user" and self.headers.get("authorization") == "Bearer good-access":
            return self._answer(200, {"id": self.server.user_id, "email": EMAIL})
        return self._answer(401, {"error_code": "bad_jwt", "msg": "invalid JWT"})

    def do_POST(self) -> None:  # noqa: N802 - http.server의 이름
        self.server.calls.append(f"POST {self.path}")
        body = json.loads(self.rfile.read(int(self.headers.get("content-length", "0"))) or b"{}")
        if self.server.down:
            return self._answer(503, {"message": "down"})
        if self.path == "/auth/v1/token?grant_type=refresh_token":
            if body.get("refresh_token") == "good-refresh":
                return self._answer(200, self._session(self.server.user_id))
            return self._answer(400, {"error_code": "refresh_token_not_found", "msg": "not found"})
        if self.path == "/auth/v1/token?grant_type=password":
            if body.get("password") == PASSWORD:
                return self._answer(200, self._session(self.server.user_id))
            return self._answer(400, {"error_code": "invalid_credentials", "msg": "Invalid login credentials"})
        return self._answer(404, {"message": "no such path"})


@pytest.fixture
def supabase() -> Iterator[FakeSupabase]:
    """이 컴퓨터 안에서만 듣는 가짜 Supabase.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    server = FakeSupabase()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


class Account:
    """임시 계좌 폴더와, 매매 컨테이너와 같은 이름의 환경 변수.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """

    def __init__(self, root: Path, url: str) -> None:
        self.folder = root / "trading"
        self.folder.mkdir()
        home = root / "home"
        home.mkdir()
        self.environ = {
            "PATH": os.environ.get("PATH", "/usr/bin"),
            "HOME": str(home),
            "ROBOFRAMEWORK_TRADING_DIR": str(self.folder),
            "ROBOFRAMEWORK_SECRETS_FILE": str(root / "no-store.json"),
            "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(root / "no-store.key"),
            "SUPABASE_URL": url,
            "SUPABASE_PUBLISHABLE_KEY": "sb_publishable_test",
            # 자식이 설치된 판이 아니라 지금 시험하는 코드를 읽게 한다.
            "PYTHONPATH": str(SRC),
        }
        self.posts: list[str] = []

    def own(self, user_id: str = OWNER) -> None:
        (self.folder / "supabase_owner.json").write_text(
            json.dumps({"user_id": user_id, "bound_at": "2026-12-01T00:00:00+00:00"})
        )

    def session(self, access: str, refresh: str, user_id: str = OWNER) -> None:
        record = {
            "access_token": access,
            "refresh_token": refresh,
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
            "user": {"id": user_id, "email": EMAIL, "email_confirmed_at": None, "created_at": None},
        }
        path = self.folder / "supabase_session.json"
        path.write_text(json.dumps(record))
        path.chmod(0o600)

    def credentials(self, password: str = PASSWORD) -> None:
        self.environ |= {"SUPABASE_EMAIL": EMAIL, "SUPABASE_PASSWORD": password}

    def check(self) -> tuple[str, int | None, dict[str, object]]:
        """매매 서비스와 같이 새 프로세스로 부르고, 상태 이름과 종료 코드와 출력을 돌려준다."""
        runner = ModuleRunner(self.environ, threading.Event())
        seen: list[tuple[int | None, str]] = []

        def run(module: str, args, timeout: float, interruptible: bool):  # type: ignore[no-untyped-def]
            result = runner(module, args, timeout, interruptible)
            seen.append((result.code, result.stdout))
            return result

        status = SessionCheck(self.folder, run, self.posts.append, lambda: NOW).check("morning")
        (code, stdout), = seen
        return status, code, json.loads(stdout)


@pytest.fixture
def account(tmp_path: Path, supabase: FakeSupabase) -> Account:
    """가짜 서버를 가리키는 빈 계좌 폴더.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    return Account(tmp_path, supabase.url)


def _signed_out_by_user(account: Account) -> None:
    (account.folder / "supabase_auto_sign_in.json").write_text(
        json.dumps({"signed_out_by_user": {"at": "2027-01-03T00:00:00+00:00"}})
    )


SETUPS = {
    "ok": lambda account, server: (account.own(), account.session("good-access", "good-refresh")),
    "renewed": lambda account, server: (account.own(), account.session("stale-access", "good-refresh")),
    "signed_in_again": lambda account, server: (
        account.own(), account.session("stale-access", "used-refresh"), account.credentials()
    ),
    "needs_password": lambda account, server: (account.own(), account.session("stale-access", "used-refresh")),
    "wrong_password": lambda account, server: (
        account.own(), account.session("stale-access", "used-refresh"), account.credentials("wrong")
    ),
    "other_user": lambda account, server: (
        account.own(), account.session("good-access", "good-refresh"), setattr(server, "user_id", STRANGER)
    ),
    "signed_out_by_user": lambda account, server: (account.own(), _signed_out_by_user(account)),
    "unreachable": lambda account, server: (
        account.own(), account.session("good-access", "good-refresh"), setattr(server, "down", True)
    ),
    "not_configured": lambda account, server: account.environ.pop("SUPABASE_URL"),
}
USABLE = {"ok", "renewed", "signed_in_again"}
TOLD = {"needs_password", "wrong_password", "other_user"}


@pytest.mark.parametrize("status", sorted(SETUPS))
def test_real_check_session_is_read_for_every_status(
    account: Account, supabase: FakeSupabase, status: str
) -> None:
    """진짜 명령의 `{"status", "detail"}` 한 줄과 종료 코드(0 또는 1)를 상태마다 그대로 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#139-회원-로그인-확인
    """
    SETUPS[status](account, supabase)
    found, code, output = account.check()
    assert found == status
    assert set(output) == {"status", "detail"} and output["status"] == status
    assert code == (0 if status in USABLE else 1)
    assert bool(account.posts) is (status in TOLD)
    assert status_line(account.folder).startswith("이력 올리기: ")
    text = json.dumps(output) + "".join(account.posts) + (account.folder / "service" / "session.json").read_text()
    for secret in (EMAIL, PASSWORD, "good-access", "good-refresh", "stale-access"):
        assert secret not in text
