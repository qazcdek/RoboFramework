"""저절로 다시 로그인하기와 check-session의 단위 테스트. Supabase Auth는 메모리 안의 가짜이고 외부를 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#11-테스트
"""

import json
import logging
import threading
import time
import urllib.parse
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main

URL = "https://example.supabase.co"
KEY = "sb_publishable_testkey123"
EMAIL = "owner-mail@example.com"
PASSWORD = "stored-password-SECRET"
OTHER = "other-mail@example.com"


class FakeAuth:
    """비밀번호 로그인, 갱신(한 번만 쓰는 갱신 토큰), 회원 묻기, 로그아웃만 아는 가짜 Supabase Auth.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    def __init__(self) -> None:
        self.users = {EMAIL: ("user-1", PASSWORD), OTHER: ("user-2", "other-password-SECRET")}
        self.tokens: dict[str, str] = {}
        self.refresh: dict[str, str] = {}
        self.requests: list[str] = []
        self.refuse_refresh = False
        self.down = False
        self.slow = 0.0
        self.on_password = None
        self.issued = 0
        self.lock = threading.Lock()

    def __call__(self, request: HttpRequest) -> HttpResponse:
        assert request.headers["apikey"] == KEY
        if self.down:
            raise MarketDataError("connection refused", kind=FailureKind.TRANSIENT)
        parts = urllib.parse.urlsplit(request.url)
        route = f"{request.method} {parts.path}?{parts.query}".rstrip("?")
        self.requests.append(route)
        body = json.loads(request.body) if request.body else {}
        if route == "POST /auth/v1/token?grant_type=password":
            if self.on_password is not None:
                self.on_password()
            known = self.users.get(body["email"])
            if known is None or known[1] != body["password"]:
                return _json(400, {"error_code": "invalid_credentials", "msg": "Invalid login credentials"})
            return self._session(known[0], body["email"])
        if route == "POST /auth/v1/token?grant_type=refresh_token":
            time.sleep(self.slow)
            with self.lock:
                user = self.refresh.pop(body["refresh_token"], None)
            if self.refuse_refresh or user is None:
                return _json(400, {"error_code": "refresh_token_already_used", "msg": "Invalid Refresh Token"})
            return self._session(user, f"{user}@example.com")
        if route == "GET /auth/v1/user":
            user = self.tokens.get(request.headers.get("authorization", "").removeprefix("Bearer "))
            if user is None:
                return _json(401, {"error_code": "bad_jwt", "msg": "invalid JWT"})
            return _json(200, {"id": user, "email": f"{user}@example.com"})
        if route == "POST /auth/v1/logout?scope=local":
            return HttpResponse(status=204, body=b"")
        raise AssertionError(f"unexpected {route}")

    def _session(self, user: str, email: str) -> HttpResponse:
        with self.lock:
            self.issued += 1
            access, refresh = f"access-{self.issued}-SECRET", f"refresh-{self.issued}-SECRET"
            self.tokens[access] = user
            self.refresh[refresh] = user
        return _json(200, {"access_token": access, "refresh_token": refresh, "token_type": "bearer",
                           "expires_in": 3600, "user": {"id": user, "email": email}})

    def count(self, grant: str) -> int:
        return sum(1 for route in self.requests if route.endswith(f"grant_type={grant}"))


def _json(status: int, body: object) -> HttpResponse:
    return HttpResponse(status=status, body=json.dumps(body).encode())


@pytest.fixture
def keeper(tmp_path: Path):
    """계좌 폴더, 가짜 Auth, 저장된 이메일·비밀번호, check-session을 부르는 함수.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    paths = AccountPaths(tmp_path / "account")
    store = tmp_path / "secrets.json"
    server = FakeAuth()
    secrets = {"SUPABASE_PUBLISHABLE_KEY": KEY, "SUPABASE_EMAIL": EMAIL, "SUPABASE_PASSWORD": PASSWORD}
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder), "SUPABASE_URL": URL,
           "ROBOFRAMEWORK_SECRETS_FILE": str(store)}

    def stamp(nonce: str) -> None:
        # 보관소의 SUPABASE_PASSWORD 항목의 논스만 흉내 낸다(값은 lookup이 준다).
        store.write_text(json.dumps({"version": 1, "key_id": "x", "entries": {
            "SUPABASE_PASSWORD": {"nonce": nonce, "ciphertext": "x"}}}), encoding="utf-8")

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, http=server, lookup=lambda name: secrets.get(name),
                    password_prompt=lambda text: PASSWORD)

    def check(capsys: pytest.CaptureFixture[str]) -> tuple[int, dict]:
        code = run("check-session", "--json")
        return code, json.loads(capsys.readouterr().out.strip().splitlines()[-1])

    def session(user: str = "user-1", *, expired: bool = False) -> None:
        answer = json.loads(server._session(user, f"{user}@example.com").body)
        at = datetime.now(UTC) + (timedelta(hours=-1) if expired else timedelta(hours=1))
        paths.folder.mkdir(parents=True, exist_ok=True)
        paths.supabase_session_file.write_text(json.dumps({
            "access_token": answer["access_token"], "refresh_token": answer["refresh_token"],
            "expires_at": at.isoformat(), "user": {"id": user, "email": f"{user}@example.com"}}), encoding="utf-8")

    stamp("nonce-1")
    return {"paths": paths, "server": server, "secrets": secrets, "env": env, "run": run, "check": check,
            "session": session, "stamp": stamp}


def test_ok_renewed_and_owner_from_session(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """쓸 수 있는 세션은 ok, 만료가 가까우면 갱신해 renewed다. 주인이 없으면 세션의 회원이 주인이 된다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    keeper["session"]()

    assert keeper["check"](capsys) == (0, {"status": "ok", "detail": "the session is usable"})
    assert json.loads(keeper["paths"].owner_file.read_text(encoding="utf-8"))["user_id"] == "user-1"
    keeper["session"](expired=True)
    code, body = keeper["check"](capsys)
    assert (code, body["status"]) == (0, "renewed")
    assert keeper["server"].count("password") == 0
    assert keeper["run"]("check-session") == 0
    assert capsys.readouterr().out.startswith("ok: ")


def test_refused_refresh_signs_in_again_once(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """갱신이 거부되면 저장된 이메일·비밀번호로 한 번 로그인해 signed_in_again이다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    server = keeper["server"]
    keeper["session"](expired=True)
    keeper["check"](capsys)  # 주인을 정한다(renewed)
    server.refuse_refresh = True
    keeper["session"](expired=True)

    assert keeper["check"](capsys) == (0, {"status": "signed_in_again",
                                           "detail": "signed in again with the stored email and password"})
    assert server.count("password") == 1
    server.refuse_refresh = False
    assert keeper["check"](capsys)[1]["status"] == "ok"
    assert not keeper["paths"].auto_sign_in_file.exists()


def test_no_auto_sign_in_after_a_person_signs_out(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """사람이 로그아웃했으면 signed_out_by_user이고 서버에 비밀번호를 보내지 않는다. 사람이 로그인하면 다시 한다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    server = keeper["server"]
    keeper["session"]()
    assert keeper["run"]("sign-out") == 0
    assert "signed_out_by_user" in json.loads(keeper["paths"].auto_sign_in_file.read_text(encoding="utf-8"))
    capsys.readouterr()

    assert keeper["check"](capsys) == (1, {"status": "signed_out_by_user",
                                           "detail": "a person signed out; run sign-in to resume"})
    assert server.count("password") == 0
    assert keeper["run"]("sign-in", "--email", EMAIL) == 0
    assert not keeper["paths"].auto_sign_in_file.exists()
    server.refuse_refresh = True
    keeper["session"](expired=True)
    capsys.readouterr()
    assert keeper["check"](capsys)[1]["status"] == "signed_in_again"


def test_wrong_password_is_sent_once_until_it_changes(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """저장된 비밀번호가 틀리면 한 번만 보내고 wrong_password를 남긴다. 저장된 비밀번호가 바뀌면 다시 한다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    server = keeper["server"]
    keeper["session"]()
    keeper["check"](capsys)
    keeper["paths"].supabase_session_file.unlink()
    keeper["secrets"]["SUPABASE_PASSWORD"] = "wrong-password-SECRET"

    assert keeper["check"](capsys)[1]["status"] == "wrong_password"
    assert keeper["check"](capsys) == (1, {"status": "wrong_password", "detail":
                                           "the stored password was refused; change SUPABASE_PASSWORD or run sign-in"})
    assert server.count("password") == 1
    mark = json.loads(keeper["paths"].auto_sign_in_file.read_text(encoding="utf-8"))["wrong_password"]
    assert mark["password_stamp"] == "store:nonce-1" and set(mark) == {"at", "password_stamp"}
    keeper["secrets"]["SUPABASE_PASSWORD"] = PASSWORD
    keeper["stamp"]("nonce-2")
    assert keeper["check"](capsys)[1]["status"] == "signed_in_again"
    assert server.count("password") == 2 and not keeper["paths"].auto_sign_in_file.exists()


def test_other_member_does_not_replace_the_session(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """저장된 계정이 계좌 폴더의 회원과 다르면 other_user이고 그 회원의 세션을 저장하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    keeper["session"]()
    keeper["check"](capsys)
    keeper["paths"].supabase_session_file.unlink()
    keeper["secrets"].update(SUPABASE_EMAIL=OTHER, SUPABASE_PASSWORD="other-password-SECRET")

    assert keeper["check"](capsys)[1]["status"] == "other_user"
    assert not keeper["paths"].supabase_session_file.exists()
    assert keeper["server"].requests[-1].endswith("/logout?scope=local")
    keeper["session"]("user-2")
    assert keeper["check"](capsys) == (1, {"status": "other_user",
                                           "detail": "this account folder uploads for another member"})


def test_needs_password_unreachable_and_not_configured(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """주인도 세션도 없거나 저장된 비밀번호가 없으면 needs_password, 닿지 않으면 unreachable, 설정이 없으면 not_configured다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    server = keeper["server"]
    assert keeper["check"](capsys)[1]["status"] == "needs_password"  # 주인도 세션도 없음
    assert server.count("password") == 0
    keeper["session"]()
    keeper["check"](capsys)
    keeper["paths"].supabase_session_file.unlink()
    del keeper["secrets"]["SUPABASE_PASSWORD"]
    assert keeper["check"](capsys)[1]["status"] == "needs_password"
    keeper["secrets"]["SUPABASE_PASSWORD"] = PASSWORD
    server.down = True
    assert keeper["check"](capsys)[1]["status"] == "unreachable"
    assert not keeper["paths"].auto_sign_in_file.exists()  # 다음에 다시 한다
    server.down = False
    assert keeper["check"](capsys)[1]["status"] == "signed_in_again"
    del keeper["env"]["SUPABASE_URL"]
    assert keeper["check"](capsys) == (1, {"status": "not_configured",
                                           "detail": "SUPABASE_URL or SUPABASE_PUBLISHABLE_KEY is not set"})


def test_two_processes_renew_without_breaking_the_session(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """두 프로세스가 함께 갱신해도 잠금 덕에 갱신은 한 번이고, 세션이 지워지거나 다시 로그인하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    server = keeper["server"]
    keeper["session"]()
    keeper["check"](capsys)
    keeper["session"](expired=True)
    server.slow = 0.2
    codes: list[int] = []

    threads = [threading.Thread(target=lambda: codes.append(keeper["run"]("check-session"))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    out = capsys.readouterr().out
    assert codes == [0, 0] and "renewed" in out and "ok" in out
    assert server.count("refresh_token") == 1 and server.count("password") == 0
    assert keeper["paths"].supabase_session_file.exists()


def test_no_password_token_or_email_left(keeper, capsys: pytest.CaptureFixture[str],
                                         caplog: pytest.LogCaptureFixture) -> None:
    """비밀번호, 토큰, 이메일이 출력, 오류, 로그, 남기는 파일에 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    caplog.set_level(logging.DEBUG)
    server = keeper["server"]
    keeper["session"]()
    keeper["run"]("check-session")
    server.refuse_refresh = True
    keeper["session"](expired=True)
    keeper["run"]("check-session", "--json")
    keeper["paths"].supabase_session_file.unlink()
    keeper["secrets"]["SUPABASE_PASSWORD"] = "wrong-password-SECRET"
    keeper["run"]("check-session", "--json")
    keeper["secrets"].update(SUPABASE_EMAIL=OTHER, SUPABASE_PASSWORD="other-password-SECRET")
    keeper["stamp"]("nonce-9")
    keeper["run"]("check-session")
    out = capsys.readouterr()
    texts = [out.out, out.err, caplog.text, keeper["paths"].auto_sign_in_file.read_text(encoding="utf-8")]
    for text in texts:
        for secret in (PASSWORD, "wrong-password-SECRET", "other-password-SECRET", "SECRET", EMAIL, OTHER,
                       "owner-mail", "user-1", "user-2"):
            assert secret not in text, secret


def test_wrong_password_that_cannot_be_recorded(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """틀린 비밀번호의 기록을 쓰지 못하면 상태는 wrong_password이고 detail이 다음 확인에서 한 번 더 보낸다고 알린다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    keeper["session"]()
    keeper["check"](capsys)
    keeper["paths"].supabase_session_file.unlink()
    keeper["secrets"]["SUPABASE_PASSWORD"] = "wrong-password-SECRET"
    keeper["paths"].auto_sign_in_file.mkdir()  # 이 자리에 파일을 쓸 수 없다

    code, body = keeper["check"](capsys)

    assert code == 1 and body["status"] == "wrong_password"
    assert "could not be recorded" in body["detail"] and "SECRET" not in body["detail"]
    assert keeper["check"](capsys)[1]["status"] == "wrong_password"
    assert keeper["server"].count("password") == 2  # 기록이 없어 한 번 더 보냄


def test_session_lock_gives_up(keeper, tmp_path: Path) -> None:
    """잠금을 오래 잡고 있으면 기다리다 포기하고 저장 오류(STORAGE)를 낸다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    from roboframework.accounts import AccountError, AccountFailure
    from roboframework.trading.member import session_lock

    target = tmp_path / "session.json"
    held = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with session_lock(target):
            held.set()
            release.wait(5)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(5)
    started = time.monotonic()
    with pytest.raises(AccountError) as caught, session_lock(target, timeout=0.3):
        pass
    release.set()
    thread.join()

    assert caught.value.kind is AccountFailure.STORAGE and time.monotonic() - started < 3
    with session_lock(target, timeout=0.3):
        pass


def test_losing_side_ends_the_received_session(keeper, capsys: pytest.CaptureFixture[str]) -> None:
    """로그인하는 사이 다른 프로세스가 다른 회원을 주인으로 정하면 받은 세션을 서버에서 끝내고 세션을 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    paths, server = keeper["paths"], keeper["server"]

    def someone_else_binds() -> None:
        paths.folder.mkdir(parents=True, exist_ok=True)
        paths.owner_file.write_text(json.dumps({"user_id": "user-2", "bound_at": "2026-12-28T00:00:00+00:00"}),
                                    encoding="utf-8")

    server.on_password = someone_else_binds

    assert keeper["run"]("sign-in", "--email", EMAIL) == 1

    assert "another member" in capsys.readouterr().err
    assert server.requests[-1].endswith("/logout?scope=local")
    assert not paths.supabase_session_file.exists()
    assert list(paths.folder.glob(".supabase_session.json.signin-*")) == []
