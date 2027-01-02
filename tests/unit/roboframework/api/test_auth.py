"""엔진 API 로그인 경로의 단위 테스트. Supabase Auth는 메모리 안의 가짜이고 외부를 부르지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import json
import logging
import urllib.parse
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roboframework.api.app import create_app
from roboframework.api.settings import ApiSettings
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError

TOKEN = "test-token-0123456789abcdef"
URL = "https://abcdefgh.supabase.co"
KEY = "sb_publishable_EXAMPLEkeyEXAMPLEkey0000"
NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
PASSWORD = "correct-horse-battery-staple"


class FakeAuthServer:
    """가입·로그인·로그아웃만 아는 가짜 Supabase Auth. 이메일마다 사용자 하나.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """

    def __init__(self) -> None:
        self.users: dict[str, tuple[str, str]] = {}
        self.requests: list[HttpRequest] = []
        self.down = False
        self.confirm_email = False
        self.issued = 0

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        assert request.headers["apikey"] == KEY
        if self.down:
            raise MarketDataError("connection refused", kind=FailureKind.TRANSIENT)
        path = urllib.parse.urlsplit(request.url)
        route = f"{request.method} {path.path}?{path.query}".rstrip("?")
        body = json.loads(request.body) if request.body else {}
        if route == "POST /auth/v1/signup":
            if body["email"] in self.users:
                return _json(422, {"error_code": "user_already_exists", "msg": f"{body['email']} exists"})
            user_id = f"user-{len(self.users) + 1}"
            self.users[body["email"]] = (user_id, body["password"])
            return _json(200, self._user(body["email"])) if self.confirm_email else self._session(body["email"])
        if route == "POST /auth/v1/token?grant_type=password":
            known = self.users.get(body["email"])
            if known is None or known[1] != body["password"]:
                return _json(400, {"error_code": "invalid_credentials", "msg": "Invalid login credentials"})
            return self._session(body["email"])
        if route == "POST /auth/v1/logout?scope=local":
            return HttpResponse(status=204, body=b"")
        raise AssertionError(f"unexpected {route}")

    def _user(self, email: str) -> dict:
        return {"id": self.users[email][0], "email": email, "email_confirmed_at": None, "created_at": None}

    def _session(self, email: str) -> HttpResponse:
        self.issued += 1
        return _json(200, {
            "access_token": f"access-{self.issued}-SECRET", "token_type": "bearer", "expires_in": 3600,
            "refresh_token": f"refresh-{self.issued}-SECRET", "user": self._user(email),
        })


def _json(status: int, body: object) -> HttpResponse:
    return HttpResponse(status=status, body=json.dumps(body).encode())


@pytest.fixture
def auth(tmp_path: Path):
    """가짜 Supabase Auth와 그것을 쓰는 앱의 클라이언트를 만드는 함수.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    server = FakeAuthServer()
    folder = tmp_path / "account"

    def client(url: str | None = URL, key: str | None = KEY) -> TestClient:
        settings = ApiSettings(trading_dir=folder, supabase_url=url)
        app = create_app(settings, token=TOKEN, clock=lambda: NOW, accounts_http=server, lookup=lambda name: key)
        return TestClient(app, base_url="http://127.0.0.1:8731", headers={"authorization": f"Bearer {TOKEN}"})

    return {"server": server, "client": client, "folder": folder,
            "session": folder / "supabase_session.json", "owner": folder / "supabase_owner.json"}


def _sign(client: TestClient, route: str, email: str, password: str = PASSWORD):
    return client.post(f"/v1/auth/{route}", json={"email": email, "password": password})


def test_sign_up_then_status_and_sign_out(auth) -> None:
    """가입하면 바로 로그인되어 계좌 폴더의 회원이 되고, 로그아웃은 세션만 지우고 회원 파일은 남긴다.

    @doc: knowledge/semantic/design/EngineApi.md#210-post-v1authsign-up
    """
    client = auth["client"]()
    assert client.get("/v1/auth/session").json() == {
        "status": "signed_out", "problem": None, "email": None, "email_confirmed": None,
        "owner_bound": False, "owner_matches": None, "uploads": "off"}

    body = _sign(client, "sign-up", "alice@example.com").json()

    assert body == {"status": "ok", "signed_in": True, "needs_confirmation": False,
                    "email": "a***@example.com", "owner_bound": True}
    assert (auth["session"].stat().st_mode & 0o777) == 0o600
    assert json.loads(auth["owner"].read_text(encoding="utf-8"))["user_id"] == "user-1"
    state = client.get("/v1/auth/session").json()
    assert state["status"] == "signed_in" and state["email"] == "a***@example.com"
    assert state["owner_matches"] is True and state["uploads"] == "on"
    assert client.post("/v1/auth/sign-out").json() == {"status": "ok", "signed_in": False}
    assert not auth["session"].exists() and auth["owner"].exists()
    assert client.get("/v1/auth/session").json()["status"] == "signed_out"
    assert client.post("/v1/auth/sign-out").json()["signed_in"] is False
    assert list(auth["folder"].glob(".supabase_session.json.signin-*")) == []


def test_sign_in_success_and_wrong_password(auth) -> None:
    """로그인 성공은 세션을 바꿔 넣고, 틀린 비밀번호는 400 invalid_credentials이며 세션을 건드리지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#29-post-v1authsign-in
    """
    client = auth["client"]()
    _sign(client, "sign-up", "alice@example.com")
    first = auth["session"].read_text(encoding="utf-8")

    wrong = _sign(client, "sign-in", "alice@example.com", "wrong-password")

    assert wrong.status_code == 400
    assert wrong.json() == {"error": {"code": "invalid_credentials", "message": "the email or password is wrong"}}
    assert auth["session"].read_text(encoding="utf-8") == first
    right = _sign(client, "sign-in", "alice@example.com")
    assert right.status_code == 200 and right.json()["email"] == "a***@example.com"
    assert auth["session"].read_text(encoding="utf-8") != first
    assert list(auth["folder"].glob(".supabase_session.json.signin-*")) == []


def test_existing_email_and_confirmation_mail(auth, tmp_path: Path) -> None:
    """이미 있는 이메일은 409 user_exists, 확인 메일을 켠 프로젝트는 로그인하지 않고 needs_confirmation이다.

    @doc: knowledge/semantic/design/EngineApi.md#212-로그인-오류
    """
    auth["server"].users["alice@example.com"] = ("user-9", PASSWORD)
    client = auth["client"]()
    response = _sign(client, "sign-up", "alice@example.com")
    assert response.status_code == 409 and response.json()["error"]["code"] == "user_exists"
    assert "alice" not in response.text
    auth["server"].confirm_email = True

    body = _sign(client, "sign-up", "bob@example.com").json()

    assert body["signed_in"] is False and body["needs_confirmation"] is True and body["owner_bound"] is False
    assert not auth["session"].exists() and not auth["owner"].exists()


def test_other_member_is_refused(auth) -> None:
    """계좌 폴더의 회원과 다른 회원의 로그인·가입은 409 other_user이고 지금 세션은 그대로다.

    @doc: knowledge/semantic/design/EngineApi.md#29-post-v1authsign-in
    """
    server = auth["server"]
    server.users["bob@example.com"] = ("user-bob", PASSWORD)
    client = auth["client"]()
    _sign(client, "sign-up", "alice@example.com")
    session = auth["session"].read_text(encoding="utf-8")

    response = _sign(client, "sign-in", "bob@example.com")

    assert response.status_code == 409 and response.json()["error"]["code"] == "other_user"
    assert auth["session"].read_text(encoding="utf-8") == session
    assert server.requests[-1].url.endswith("/logout?scope=local")
    calls = len(server.requests)
    assert _sign(client, "sign-up", "carol@example.com").json()["error"]["code"] == "other_user"
    assert len(server.requests) == calls  # 가입은 서버를 부르지 않는다.
    client.post("/v1/auth/sign-out")
    assert _sign(client, "sign-in", "bob@example.com").json()["error"]["code"] == "other_user"
    assert not auth["session"].exists()
    assert list(auth["folder"].glob(".supabase_session.json.signin-*")) == []


def test_existing_session_without_owner_file_is_the_baseline(auth) -> None:
    """회원 파일이 없으면 지금 세션의 회원(명령줄 sign-in)이 기준이다.

    @doc: knowledge/semantic/design/EngineApi.md#29-post-v1authsign-in
    """
    server = auth["server"]
    server.users["bob@example.com"] = ("user-bob", PASSWORD)
    client = auth["client"]()
    _sign(client, "sign-up", "alice@example.com")
    auth["owner"].unlink()

    assert client.get("/v1/auth/session").json()["owner_bound"] is False
    assert _sign(client, "sign-in", "bob@example.com").json()["error"]["code"] == "other_user"
    assert _sign(client, "sign-in", "alice@example.com").status_code == 200
    owner = json.loads(auth["owner"].read_text(encoding="utf-8"))["user_id"]
    assert owner == server.users["alice@example.com"][0]
    auth["owner"].write_text(json.dumps({"user_id": "user-bob", "bound_at": NOW.isoformat()}), encoding="utf-8")
    state = client.get("/v1/auth/session").json()
    assert state["owner_matches"] is False and state["uploads"] == "off"


def test_unreachable_and_not_configured(auth) -> None:
    """Supabase에 닿지 않으면 503 supabase_unreachable, 설정이 없으면 not_configured이고 계좌 경로는 그대로 돈다.

    @doc: knowledge/semantic/design/EngineApi.md#212-로그인-오류
    """
    client = auth["client"]()
    auth["server"].down = True
    response = _sign(client, "sign-in", "alice@example.com")
    assert response.status_code == 503 and response.json()["error"]["code"] == "supabase_unreachable"
    assert client.get("/v1/account").json()["status"] == "empty"
    for bare in (auth["client"](url=None), auth["client"](key=None), auth["client"](url="ftp://x")):
        assert bare.get("/v1/auth/session").json()["status"] == "not_configured"
        refused = _sign(bare, "sign-in", "alice@example.com")
        assert refused.status_code == 503 and refused.json()["error"]["code"] == "not_configured"
        assert bare.get("/v1/safety").status_code == 200
    auth["session"].parent.mkdir(parents=True, exist_ok=True)
    auth["session"].write_text("{}", encoding="utf-8")
    # 회원 파일이 없으면 세션의 회원을 정할 수 없으므로 로그아웃하지 않는다.
    kept = auth["client"](url=None).post("/v1/auth/sign-out")
    assert kept.status_code == 503 and kept.json()["error"]["code"] == "not_configured"
    assert auth["session"].exists()
    auth["owner"].write_text(json.dumps({"user_id": "user-1", "bound_at": NOW.isoformat()}), encoding="utf-8")
    assert auth["client"](url=None).post("/v1/auth/sign-out").json()["signed_in"] is False
    assert not auth["session"].exists()


def test_bad_bodies(auth) -> None:
    """본문이 JSON 객체가 아니거나 이메일·비밀번호가 틀린 모양이면 400 bad_request이고 서버를 부르지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#212-로그인-오류
    """
    client = auth["client"]()
    for body in (b"{oops", b"[]", json.dumps({"email": "a@example.com"}).encode(),
                 json.dumps({"email": "not-an-email", "password": "x"}).encode(),
                 json.dumps({"email": "a b@example.com", "password": "x"}).encode(),
                 *(json.dumps({"email": shape, "password": "x"}).encode()
                   for shape in ("a@@b.c", "@b.c", "a@.c", "a@b.", "a@b@c.d")),
                 json.dumps({"email": "a@example.com", "password": "x" * 1001}).encode()):
        response = client.post("/v1/auth/sign-in", content=body)
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request"
    assert auth["server"].requests == []


def test_no_password_token_or_email_in_answers_and_logs(auth, caplog: pytest.LogCaptureFixture) -> None:
    """응답, 오류 글, 로그에 비밀번호, 세션 토큰, 이메일 원문이 없다.

    @doc: knowledge/semantic/design/EngineApi.md#212-로그인-오류
    """
    caplog.set_level(logging.DEBUG)
    server = auth["server"]
    server.users["bob@example.com"] = ("user-bob", "bob-password-SECRET")
    client = auth["client"]()
    texts = [
        _sign(client, "sign-up", "alice@example.com").text,
        _sign(client, "sign-in", "alice@example.com", "wrong-password-SECRET").text,
        _sign(client, "sign-in", "alice@example.com").text,
        _sign(client, "sign-in", "bob@example.com", "bob-password-SECRET").text,
        _sign(client, "sign-up", "alice@example.com").text,
        client.get("/v1/auth/session").text,
        client.post("/v1/auth/sign-out").text,
    ]
    for text in [*texts, caplog.text]:
        for secret in (PASSWORD, "wrong-password-SECRET", "bob-password-SECRET", "access-", "refresh-",
                       "alice@example.com", "bob@example.com", "user-1", "user-2", "user-bob", TOKEN):
            assert secret not in text, secret


def test_sign_out_without_owner_binds_the_session_member(auth) -> None:
    """회원 파일 없이 세션만 있으면 로그아웃이 그 회원을 먼저 회원으로 정해, 뒤이은 다른 회원의 로그인이 거부된다.

    @doc: knowledge/semantic/design/EngineApi.md#211-post-v1authsign-out
    """
    server = auth["server"]
    server.users["bob@example.com"] = ("user-bob", PASSWORD)
    client = auth["client"]()
    _sign(client, "sign-up", "alice@example.com")
    auth["owner"].unlink()  # 지금 사용자의 폴더: 세션은 있고 회원 파일은 없음

    assert client.post("/v1/auth/sign-out").json() == {"status": "ok", "signed_in": False}

    alice = server.users["alice@example.com"][0]
    assert json.loads(auth["owner"].read_text(encoding="utf-8"))["user_id"] == alice
    assert not auth["session"].exists()
    refused = _sign(client, "sign-in", "bob@example.com")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "other_user"
    assert not auth["session"].exists()


def test_sign_out_keeps_the_session_when_the_owner_file_cannot_be_written(auth) -> None:
    """회원 파일을 쓰지 못하면 로그아웃하지 않고 500 session_storage이며 세션 파일은 그대로다.

    @doc: knowledge/semantic/design/EngineApi.md#211-post-v1authsign-out
    """
    client = auth["client"]()
    _sign(client, "sign-up", "alice@example.com")
    auth["owner"].unlink()
    session = auth["session"].read_text(encoding="utf-8")
    auth["folder"].chmod(0o500)
    try:
        response = client.post("/v1/auth/sign-out")
    finally:
        auth["folder"].chmod(0o700)

    assert response.status_code == 500 and response.json()["error"]["code"] == "session_storage"
    assert auth["session"].read_text(encoding="utf-8") == session and not auth["owner"].exists()
    assert not any(r.url.endswith("/logout?scope=local") for r in auth["server"].requests)


def test_sign_up_binds_the_session_member_first(auth) -> None:
    """회원 파일 없이 세션이 있으면 가입이 그 회원을 먼저 회원으로 정하고 서버를 부르지 않고 거부한다.

    @doc: knowledge/semantic/design/EngineApi.md#210-post-v1authsign-up
    """
    server = auth["server"]
    client = auth["client"]()
    _sign(client, "sign-up", "alice@example.com")
    auth["owner"].unlink()
    calls = len(server.requests)

    response = _sign(client, "sign-up", "carol@example.com")

    assert response.status_code == 409 and response.json()["error"]["code"] == "other_user"
    assert len(server.requests) == calls
    owner = json.loads(auth["owner"].read_text(encoding="utf-8"))["user_id"]
    assert owner == server.users["alice@example.com"][0]


def test_first_sign_in_reports_the_new_owner(auth) -> None:
    """회원 파일도 세션도 없으면 처음 로그인한 회원이 회원이 되고 owner_newly_bound가 참, 다시 로그인하면 거짓이다.

    @doc: knowledge/semantic/design/EngineApi.md#29-post-v1authsign-in
    """
    auth["server"].users["alice@example.com"] = ("user-alice", PASSWORD)
    client = auth["client"]()

    first = _sign(client, "sign-in", "alice@example.com").json()
    again = _sign(client, "sign-in", "alice@example.com").json()

    assert first["owner_bound"] is True and first["owner_newly_bound"] is True
    assert again["owner_newly_bound"] is False


def test_stale_sign_in_files_are_removed(auth) -> None:
    """로그인 도중 죽어 남은 임시 세션 파일은 API를 켤 때와 다음 로그인 때 지운다.

    @doc: knowledge/semantic/design/EngineApi.md#29-post-v1authsign-in
    """
    folder = auth["folder"]
    folder.mkdir(parents=True)
    stale = folder / ".supabase_session.json.signin-deadbeefdeadbeef"
    stale.write_text('{"access_token": "access-dead-SECRET"}', encoding="utf-8")
    other = folder / "keep.json"
    other.write_text("{}", encoding="utf-8")

    client = auth["client"]()

    assert not stale.exists() and other.exists()
    stale.write_text('{"access_token": "access-dead-SECRET"}', encoding="utf-8")
    auth["server"].users["alice@example.com"] = ("user-alice", PASSWORD)
    assert _sign(client, "sign-in", "alice@example.com").status_code == 200
    assert list(folder.glob(".supabase_session.json.signin-*")) == []
