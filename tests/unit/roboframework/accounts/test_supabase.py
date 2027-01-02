"""Supabase 회원 계정 연결 roboframework.accounts.supabase를 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import base64
import json
import logging
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.accounts import (
    AccountError,
    AccountFailure,
    AccountUser,
    SignUpResult,
    SupabaseAuth,
)
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError

URL = "https://abcdefgh.supabase.co"
KEY = "sb_publishable_EXAMPLEkeyEXAMPLEkey0000"
PASSWORD = "correct-horse-battery-staple"
NOW = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)
USER = {
    "id": "8d0fd2b3-0000-4000-8000-000000000001",
    "email": "me@example.org",
    "email_confirmed_at": "2026-12-24T05:00:00.123456789Z",
    "created_at": "2026-12-01T00:00:00Z",
}


def _json(status: int, body: object) -> HttpResponse:
    return HttpResponse(status=status, body=json.dumps(body).encode())


def _session(number: int = 1, expires_in: int = 3600) -> HttpResponse:
    return _json(
        200,
        {
            "access_token": f"access-token-{number}-SECRET",
            "token_type": "bearer",
            "expires_in": expires_in,
            "expires_at": 0,
            "refresh_token": f"refresh-token-{number}-SECRET",
            "user": USER,
        },
    )


def _fail(status: int, code: str | None = None, message: str = "failed") -> HttpResponse:
    body: dict[str, Any] = {"code": status, "msg": message}
    if code is not None:
        body["error_code"] = code
    return _json(status, body)


def _jwt(role: str) -> str:
    def part(data: object) -> str:
        return base64.urlsafe_b64encode(json.dumps(data).encode()).decode().rstrip("=")

    return f"{part({'alg': 'HS256'})}.{part({'role': role})}.signature"


class FakeSupabase:
    """Supabase Auth를 흉내 내는 가짜 HTTP. 응답을 차례로 준다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.responses: list[HttpResponse | Exception] = []
        self.requests: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def paths(self) -> list[str]:
        return [f"{r.method} {r.url.removeprefix(URL)}" for r in self.requests]

    def body(self, index: int) -> dict[str, Any]:
        return json.loads(self.requests[index].body or b"")


@pytest.fixture
def fake() -> FakeSupabase:
    """가짜 Supabase Auth.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return FakeSupabase()


@pytest.fixture
def clock() -> list[datetime]:
    """연결이 읽는 지금 시각. 테스트가 바꾼다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return [NOW]


@pytest.fixture
def session_path(tmp_path: Path) -> Path:
    """세션 파일 자리.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return tmp_path / "account" / "session.json"


@pytest.fixture
def make_auth(
    fake: FakeSupabase, clock: list[datetime], session_path: Path
) -> Callable[..., SupabaseAuth]:
    """가짜 HTTP와 시계로 연결을 만드는 함수.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def make(**overrides: object) -> SupabaseAuth:
        arguments: dict[str, object] = {
            "url": URL,
            "publishable_key": KEY,
            "session_path": session_path,
            "http": fake,
            "clock": lambda: clock[0],
        }
        arguments.update(overrides)
        return SupabaseAuth(**arguments)  # type: ignore[arg-type]

    return make


def _signed_in(make_auth: Callable[..., SupabaseAuth], fake: FakeSupabase) -> SupabaseAuth:
    fake.responses.append(_session(1))
    auth = make_auth()
    auth.sign_in("me@example.org", PASSWORD)
    return auth


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"url": "http://abcdefgh.supabase.co"}, ValueError),
        ({"url": "https://abcdefgh.supabase.co/rest/v1"}, ValueError),
        ({"url": "https://user@abcdefgh.supabase.co"}, ValueError),
        ({"url": "https://"}, ValueError),
        ({"url": 3}, TypeError),
        ({"publishable_key": ""}, ValueError),
        ({"publishable_key": "sb_secret_EXAMPLE0000"}, ValueError),
        ({"publishable_key": _jwt("service_role")}, ValueError),
        ({"session_path": 3}, TypeError),
        ({"refresh_margin": timedelta(seconds=-1)}, ValueError),
        ({"http": "web"}, TypeError),
    ],
)
def test_constructor_checks_arguments(
    make_auth: Callable[..., SupabaseAuth], overrides: dict[str, object], error: type
) -> None:
    """주소는 https(로컬만 http), 키는 공개 키여야 하고 비밀 키·서비스 역할 키는 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#91-만들기
    """
    with pytest.raises(error) as raised:
        make_auth(**overrides)
    assert "sb_secret_EXAMPLE" not in str(raised.value)


def test_local_url_anon_key_and_repr(make_auth: Callable[..., SupabaseAuth]) -> None:
    """로컬 http 주소와 예전 anon 키는 받고, repr에는 주소만 있다.

    @doc: knowledge/semantic/design/Connectors.md#91-만들기
    """
    auth = make_auth(url="http://127.0.0.1:54321/", publishable_key=_jwt("anon"))
    assert repr(auth) == "SupabaseAuth(url=http://127.0.0.1:54321)"
    assert KEY not in repr(make_auth())


def test_from_env_reads_url_and_key(session_path: Path, fake: FakeSupabase) -> None:
    """from_env는 SUPABASE_URL과 SUPABASE_PUBLISHABLE_KEY를 읽고, 없으면 이름만 담은 CONFIG 오류다.

    @doc: knowledge/semantic/design/Connectors.md#91-만들기
    """
    asked: list[str] = []

    def lookup(name: str) -> str:
        asked.append(name)
        return KEY

    auth = SupabaseAuth.from_env(
        session_path=session_path, lookup=lookup, environ={"SUPABASE_URL": URL}, http=fake
    )
    assert repr(auth) == f"SupabaseAuth(url={URL})" and asked == ["SUPABASE_PUBLISHABLE_KEY"]
    for environ, key_lookup in [({}, lookup), ({"SUPABASE_URL": URL}, lambda name: None)]:
        with pytest.raises(AccountError) as raised:
            SupabaseAuth.from_env(session_path=session_path, lookup=key_lookup, environ=environ)
        assert raised.value.kind is AccountFailure.CONFIG

    def broken(name: str) -> str:
        raise RuntimeError(f"cannot decrypt {KEY}")

    with pytest.raises(AccountError) as raised:
        SupabaseAuth.from_env(session_path=session_path, lookup=broken, environ={"SUPABASE_URL": URL})
    assert KEY not in str(raised.value) and raised.value.__context__ is None


def test_sign_in_saves_a_private_session(
    make_auth: Callable[..., SupabaseAuth], fake: FakeSupabase, session_path: Path
) -> None:
    """로그인은 공개 키를 apikey 헤더로만 보내고 세션을 주인만 읽는 파일에 둔다.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    @doc: knowledge/semantic/design/Connectors.md#94-세션-파일
    """
    auth = _signed_in(make_auth, fake)
    request = fake.requests[0]
    assert fake.paths() == ["POST /auth/v1/token?grant_type=password"]
    assert request.headers == {"apikey": KEY, "content-type": "application/json"}
    assert fake.body(0) == {"email": "me@example.org", "password": PASSWORD}
    assert stat.S_IMODE(session_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(session_path.parent.stat().st_mode) == 0o700
    saved = json.loads(session_path.read_text())
    assert saved["access_token"] == "access-token-1-SECRET"
    assert saved["refresh_token"] == "refresh-token-1-SECRET"
    assert saved["expires_at"] == (NOW + timedelta(seconds=3600)).isoformat()
    user = auth.session_user()
    assert user == AccountUser(
        id=USER["id"],
        email="me@example.org",
        email_confirmed_at=datetime(2026, 12, 24, 5, 0, 0, 123456, tzinfo=UTC),
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )
    assert user is not None and user.email_confirmed
    assert make_auth().session_user() == user


def test_sign_up_with_and_without_email_confirmation(
    make_auth: Callable[..., SupabaseAuth], fake: FakeSupabase, session_path: Path
) -> None:
    """가입 응답에 세션이 있으면 로그인한 것이고, 없으면 이메일 확인을 기다린다.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    """
    pending = {**USER, "email_confirmed_at": None, "confirmation_sent_at": "2026-12-24T06:00:00Z"}
    fake.responses += [_json(200, pending), _session(1)]
    auth = make_auth()
    result = auth.sign_up(" me@example.org ", PASSWORD)
    assert result == SignUpResult(
        user=AccountUser(
            id=USER["id"],
            email="me@example.org",
            created_at=datetime(2026, 12, 1, tzinfo=UTC),
        ),
        signed_in=False,
    )
    assert not session_path.exists() and auth.session_user() is None
    assert fake.paths()[0] == "POST /auth/v1/signup"
    assert fake.body(0)["email"] == "me@example.org"
    assert auth.sign_up("me@example.org", PASSWORD).signed_in
    assert session_path.exists()


def test_credentials_are_checked_before_calling(
    make_auth: Callable[..., SupabaseAuth], fake: FakeSupabase
) -> None:
    """이메일 모양과 빈 비밀번호는 부르기 전에 거르고, 오류에 비밀번호가 없다.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    """
    auth = make_auth()
    for email, password, error in [
        ("me", PASSWORD, ValueError),
        ("me@example", PASSWORD, ValueError),
        ("me@example.org", "", ValueError),
        (5, PASSWORD, TypeError),
        ("me@example.org", None, TypeError),
    ]:
        with pytest.raises(error) as raised:
            auth.sign_in(email, password)  # type: ignore[arg-type]
        assert PASSWORD not in str(raised.value)
    assert fake.requests == []


def test_access_token_refreshes_near_expiry(
    make_auth: Callable[..., SupabaseAuth],
    fake: FakeSupabase,
    clock: list[datetime],
    session_path: Path,
) -> None:
    """만료까지 여유가 있으면 그대로, refresh_margin 안이면 갱신한 새 토큰을 저장하고 준다.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    @doc: knowledge/semantic/design/Connectors.md#94-세션-파일
    """
    auth = _signed_in(make_auth, fake)
    clock[0] = NOW + timedelta(seconds=3539)
    assert auth.access_token() == "access-token-1-SECRET"
    clock[0] = NOW + timedelta(seconds=3540)
    fake.responses.append(_session(2))
    assert auth.access_token() == "access-token-2-SECRET"
    assert fake.paths()[-1] == "POST /auth/v1/token?grant_type=refresh_token"
    assert fake.body(1) == {"refresh_token": "refresh-token-1-SECRET"}
    assert json.loads(session_path.read_text())["refresh_token"] == "refresh-token-2-SECRET"


def test_rejected_refresh_clears_the_session(
    make_auth: Callable[..., SupabaseAuth], fake: FakeSupabase, session_path: Path
) -> None:
    """갱신이 거부되면 세션 파일을 지우고 SESSION_EXPIRED를 낸다. 잠깐의 실패는 지우지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#93-오류
    """
    auth = _signed_in(make_auth, fake)
    fake.responses.append(_fail(503, None, "busy"))
    with pytest.raises(AccountError) as raised:
        auth.refresh()
    assert raised.value.kind is AccountFailure.TRANSIENT and session_path.exists()
    fake.responses.append(_fail(400, "refresh_token_already_used", "Invalid Refresh Token"))
    with pytest.raises(AccountError) as raised:
        auth.refresh()
    assert raised.value.kind is AccountFailure.SESSION_EXPIRED
    assert raised.value.code == "refresh_token_already_used"
    assert not session_path.exists() and auth.session_user() is None
    with pytest.raises(AccountError) as raised:
        auth.access_token()
    assert raised.value.kind is AccountFailure.NOT_SIGNED_IN


def test_current_user_refreshes_once_when_the_token_is_rejected(
    make_auth: Callable[..., SupabaseAuth], fake: FakeSupabase
) -> None:
    """현재 사용자 확인은 접근 토큰을 Bearer로 보내고, 거부되면 한 번 갱신해 다시 묻는다.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    """
    auth = _signed_in(make_auth, fake)
    fake.responses += [_fail(401, "bad_jwt", "invalid JWT"), _session(2), _json(200, USER)]
    user = auth.current_user()
    assert user.id == USER["id"]
    assert fake.paths()[1:] == [
        "GET /auth/v1/user",
        "POST /auth/v1/token?grant_type=refresh_token",
        "GET /auth/v1/user",
    ]
    assert fake.requests[1].headers["authorization"] == "Bearer access-token-1-SECRET"
    assert fake.requests[3].headers["authorization"] == "Bearer access-token-2-SECRET"
    assert fake.requests[1].headers["apikey"] == KEY
    fake.responses.append(_fail(500, None))
    with pytest.raises(AccountError) as raised:
        auth.current_user()
    assert raised.value.kind is AccountFailure.TRANSIENT


def test_sign_out_removes_the_session_even_if_the_server_fails(
    make_auth: Callable[..., SupabaseAuth],
    fake: FakeSupabase,
    session_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """로그아웃은 이 컴퓨터의 세션만 끝내고, 서버가 실패해도 경고만 남기고 파일을 지운다.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    """
    auth = _signed_in(make_auth, fake)
    fake.responses.append(HttpResponse(status=204, body=b""))
    auth.sign_out()
    assert fake.paths()[-1] == "POST /auth/v1/logout?scope=local"
    assert fake.requests[-1].headers["authorization"] == "Bearer access-token-1-SECRET"
    assert not session_path.exists()
    auth.sign_out()
    assert len(fake.requests) == 2
    auth = _signed_in(make_auth, fake)
    fake.responses.append(MarketDataError("down", kind=FailureKind.TRANSIENT))
    with caplog.at_level(logging.WARNING, logger="roboframework.accounts.supabase"):
        auth.sign_out()
    assert "sign out on the server failed: TRANSIENT" in caplog.text
    assert not session_path.exists()


@pytest.mark.parametrize(
    ("response", "kind"),
    [
        (_fail(400, "invalid_credentials", "Invalid login credentials"), AccountFailure.INVALID_CREDENTIALS),
        (_fail(400, "email_not_confirmed"), AccountFailure.EMAIL_NOT_CONFIRMED),
        (_fail(422, "user_already_exists"), AccountFailure.USER_EXISTS),
        (_fail(422, "email_exists"), AccountFailure.USER_EXISTS),
        (_fail(422, "weak_password"), AccountFailure.WEAK_PASSWORD),
        (_fail(429, "over_request_rate_limit"), AccountFailure.RATE_LIMIT),
        (_fail(429, "over_email_send_rate_limit"), AccountFailure.RATE_LIMIT),
        (_fail(429), AccountFailure.RATE_LIMIT),
        (_fail(422, "signup_disabled"), AccountFailure.SIGNUP_DISABLED),
        (_fail(400, "email_address_invalid"), AccountFailure.INVALID_INPUT),
        (_fail(422, "validation_failed"), AccountFailure.INVALID_INPUT),
        (_json(400, {"error": "invalid_grant", "error_description": "Invalid login credentials"}), AccountFailure.INVALID_CREDENTIALS),
        (_json(400, {"code": "invalid_credentials", "message": "Invalid login credentials"}), AccountFailure.INVALID_CREDENTIALS),
        (_fail(502), AccountFailure.TRANSIENT),
        (_fail(418), AccountFailure.UNKNOWN),
        (_json(200, {"access_token": "x"}), AccountFailure.MALFORMED),
        (HttpResponse(status=200, body=b"<html>"), AccountFailure.MALFORMED),
        (MarketDataError("timed out", kind=FailureKind.TRANSIENT), AccountFailure.TRANSIENT),
    ],
)
def test_sign_in_failures_have_kinds(
    make_auth: Callable[..., SupabaseAuth],
    fake: FakeSupabase,
    session_path: Path,
    response: HttpResponse | Exception,
    kind: AccountFailure,
) -> None:
    """오류 코드(새 모양과 예전 모양)와 HTTP 상태로 종류를 정하고 세션을 남기지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#93-오류
    """
    fake.responses.append(response)
    with pytest.raises(AccountError) as raised:
        make_auth().sign_in("me@example.org", PASSWORD)
    assert raised.value.kind is kind
    assert not session_path.exists()


def test_session_file_problems_are_storage_errors(
    make_auth: Callable[..., SupabaseAuth],
    fake: FakeSupabase,
    session_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """깨진 세션 파일과 쓰지 못하는 세션은 STORAGE 오류다.

    @doc: knowledge/semantic/design/Connectors.md#94-세션-파일
    """
    import roboframework.accounts.supabase as supabase

    session_path.parent.mkdir(parents=True)
    session_path.write_text('{"access_token": 1}', encoding="utf-8")
    with pytest.raises(AccountError) as raised:
        make_auth().access_token()
    assert raised.value.kind is AccountFailure.STORAGE
    session_path.unlink()

    def fail(path: Path, text: str) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(supabase, "write_private_file", fail)
    fake.responses.append(_session(1))
    with pytest.raises(AccountError) as raised:
        make_auth().sign_in("me@example.org", PASSWORD)
    assert raised.value.kind is AccountFailure.STORAGE


def test_secrets_never_reach_logs_errors_or_repr(
    make_auth: Callable[..., SupabaseAuth],
    fake: FakeSupabase,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """키, 비밀번호, 접근·갱신 토큰은 서버나 HTTP 함수가 되돌려도 로그·예외·repr에서 가린다.

    @doc: knowledge/semantic/design/Connectors.md#95-비밀-숨기기
    """
    secrets = [KEY, PASSWORD, "access-token-1-SECRET", "refresh-token-1-SECRET"]
    with caplog.at_level(logging.DEBUG, logger="roboframework.accounts.supabase"):
        fake.responses.append(_fail(400, "invalid_credentials", f"bad password {PASSWORD}"))
        with pytest.raises(AccountError) as wrong:
            make_auth().sign_in("me@example.org", PASSWORD)
        auth = _signed_in(make_auth, fake)
        fake.responses.append(
            _fail(400, "refresh_token_not_found", "token refresh-token-1-SECRET unknown")
        )
        with pytest.raises(AccountError) as refresh:
            auth.refresh()
        auth = _signed_in(make_auth, fake)
        fake.responses.append(OSError(f"apikey {KEY} Bearer access-token-1-SECRET refused"))
        with pytest.raises(AccountError) as network:
            auth.current_user()
    texts = [caplog.text, str(wrong.value), str(refresh.value), str(network.value), repr(auth)]
    texts += [repr(auth.session_user()), repr(auth._session)]  # noqa: SLF001
    for text in texts:
        for secret in secrets:
            assert secret not in text
    assert "***" in str(wrong.value) and "***" in str(network.value)
    assert network.value.__cause__ is None and network.value.__context__ is None
    assert "me@example.org" not in caplog.text


def test_email_echoed_by_the_server_is_hidden(
    make_auth: Callable[..., SupabaseAuth],
    fake: FakeSupabase,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """서버가 오류 글에 이메일을 되돌려 보내도 예외 글과 로그에 이메일이 없다.

    @doc: knowledge/semantic/design/Connectors.md#95-비밀-숨기기
    """
    email = "someone.private@example.org"
    fake.responses += [
        _fail(422, "user_already_exists", f"User {email} already registered"),
        _json(400, {"error": "invalid_grant", "error_description": f"no user {email}"}),
        OSError(f"connection reset while sending {email}"),
    ]
    auth = make_auth()
    errors = []
    with caplog.at_level(logging.DEBUG, logger="roboframework.accounts.supabase"):
        for call in (auth.sign_up, auth.sign_in, auth.sign_in):
            with pytest.raises(AccountError) as raised:
                call(email, PASSWORD)
            errors.append(raised.value)
    assert [e.kind for e in errors] == [
        AccountFailure.USER_EXISTS,
        AccountFailure.INVALID_CREDENTIALS,
        AccountFailure.TRANSIENT,
    ]
    for error in errors:
        assert email not in str(error) and "***" in str(error)
    assert email not in caplog.text


def test_redirect_is_not_a_sign_in(make_auth: Callable[..., SupabaseAuth], fake: FakeSupabase, session_path: Path) -> None:
    """3xx는 로그인 성공이 아니고 세션 파일을 쓰지 않는다. 키와 Location은 글에 없다.

    @doc: knowledge/semantic/design/Connectors.md#93-오류
    """
    fake.responses.append(
        HttpResponse(status=307, body=b"{}", headers={"location": f"https://x.example/?apikey={KEY}"})
    )
    with pytest.raises(AccountError) as raised:
        make_auth().sign_in("me@example.org", PASSWORD)
    assert raised.value.kind is AccountFailure.UNKNOWN
    assert KEY not in str(raised.value) and "x.example" not in str(raised.value)
    assert not session_path.exists() and len(fake.requests) == 1
