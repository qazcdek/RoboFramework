"""Supabase Auth로 회원 계정의 가입, 로그인, 세션 갱신, 로그아웃, 현재 사용자 확인을 하는 연결.

공개 키만 쓰고 서비스 역할 키는 받지 않는다. 세션 토큰은 주인만 읽는 파일에 둔다.

@doc: knowledge/semantic/design/Connectors.md#9-회원-계정
"""

import base64
import binascii
import enum
import json
import logging
import os
import re
import urllib.parse
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from roboframework.market import require_aware
from roboframework.marketdata.files import write_private_file
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    require_callable,
    require_secret,
    send_request,
    urllib_http,
)
from roboframework.marketdata.pacing import require_duration
from roboframework.marketdata.source import FailureKind, MarketDataError

_LOG = logging.getLogger(__name__)
_URL_NAME = "SUPABASE_URL"
_KEY_NAME = "SUPABASE_PUBLISHABLE_KEY"
_SECRET_PREFIX = "sb_secret_"
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1"})
_EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
_FRACTION = re.compile(r"(\.\d{6})\d+")


class AccountFailure(enum.StrEnum):
    """계정 연결 실패의 종류. 부르는 쪽(화면)은 이 값으로 사용자에게 보일 글을 고른다.

    @doc: knowledge/semantic/design/Connectors.md#93-오류
    """

    INVALID_CREDENTIALS = "INVALID_CREDENTIALS"
    EMAIL_NOT_CONFIRMED = "EMAIL_NOT_CONFIRMED"
    USER_EXISTS = "USER_EXISTS"
    WEAK_PASSWORD = "WEAK_PASSWORD"
    RATE_LIMIT = "RATE_LIMIT"
    SESSION_EXPIRED = "SESSION_EXPIRED"
    NOT_SIGNED_IN = "NOT_SIGNED_IN"
    SIGNUP_DISABLED = "SIGNUP_DISABLED"
    INVALID_INPUT = "INVALID_INPUT"
    TRANSIENT = "TRANSIENT"
    MALFORMED = "MALFORMED"
    STORAGE = "STORAGE"
    CONFIG = "CONFIG"
    UNKNOWN = "UNKNOWN"


_CODE_KINDS = {
    "invalid_credentials": AccountFailure.INVALID_CREDENTIALS,
    "email_not_confirmed": AccountFailure.EMAIL_NOT_CONFIRMED,
    "user_already_exists": AccountFailure.USER_EXISTS,
    "email_exists": AccountFailure.USER_EXISTS,
    "weak_password": AccountFailure.WEAK_PASSWORD,
    "over_request_rate_limit": AccountFailure.RATE_LIMIT,
    "over_email_send_rate_limit": AccountFailure.RATE_LIMIT,
    "refresh_token_not_found": AccountFailure.SESSION_EXPIRED,
    "refresh_token_already_used": AccountFailure.SESSION_EXPIRED,
    "session_not_found": AccountFailure.SESSION_EXPIRED,
    "session_expired": AccountFailure.SESSION_EXPIRED,
    "bad_jwt": AccountFailure.SESSION_EXPIRED,
    "user_not_found": AccountFailure.SESSION_EXPIRED,
    "no_authorization": AccountFailure.NOT_SIGNED_IN,
    "signup_disabled": AccountFailure.SIGNUP_DISABLED,
    "email_provider_disabled": AccountFailure.SIGNUP_DISABLED,
    "email_address_invalid": AccountFailure.INVALID_INPUT,
    "validation_failed": AccountFailure.INVALID_INPUT,
}


class AccountError(Exception):
    """계정 연결의 실패. kind는 종류, status는 HTTP 상태, code는 응답의 오류 코드다.

    @doc: knowledge/semantic/design/Connectors.md#93-오류
    """

    def __init__(
        self,
        message: str,
        *,
        kind: AccountFailure = AccountFailure.UNKNOWN,
        status: int | None = None,
        code: str | None = None,
    ) -> None:
        super().__init__(message)
        self._kind = kind
        self._status = status
        self._code = code

    @property
    def kind(self) -> AccountFailure:
        """실패의 종류."""
        return self._kind

    @property
    def status(self) -> int | None:
        """HTTP 상태. 응답을 받지 못했으면 None."""
        return self._status

    @property
    def code(self) -> str | None:
        """응답의 오류 코드. 없으면 None."""
        return self._code


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountUser:
    """로그인한 회원 한 명.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    """

    id: str
    email: str | None
    email_confirmed_at: datetime | None = None
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("id must be a non-empty string")
        if self.email is not None and not isinstance(self.email, str):
            raise TypeError(f"email must be str or None, got {type(self.email).__name__}")
        for name in ("email_confirmed_at", "created_at"):
            value = getattr(self, name)
            if value is not None:
                require_aware(value, name)

    @property
    def email_confirmed(self) -> bool:
        """이메일 확인을 마쳤는지."""
        return self.email_confirmed_at is not None


@dataclass(frozen=True, slots=True, kw_only=True)
class SignUpResult:
    """가입 결과. 이메일 확인을 켠 프로젝트면 signed_in이 거짓이다.

    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    """

    user: AccountUser
    signed_in: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class _Session:
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    expires_at: datetime
    user: AccountUser

    def to_json(self) -> str:
        return json.dumps(
            {
                "access_token": self.access_token,
                "refresh_token": self.refresh_token,
                "expires_at": self.expires_at.isoformat(),
                "user": _user_json(self.user),
            }
        )

    @classmethod
    def from_json(cls, data: object) -> "_Session":
        if not isinstance(data, dict):
            raise ValueError("session must be an object")
        access, refresh = data["access_token"], data["refresh_token"]
        if not isinstance(access, str) or not access or not isinstance(refresh, str) or not refresh:
            raise ValueError("tokens must be non-empty strings")
        expires_at = datetime.fromisoformat(data["expires_at"])
        require_aware(expires_at, "expires_at")
        user = _user(data["user"])
        return cls(access_token=access, refresh_token=refresh, expires_at=expires_at, user=user)


class SupabaseAuth:
    """Supabase 프로젝트 하나의 회원 계정 연결. 세션은 session_path 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Connectors.md#91-만들기
    @doc: knowledge/semantic/design/Connectors.md#92-메서드
    @doc: knowledge/semantic/design/Connectors.md#94-세션-파일
    @doc: knowledge/semantic/design/Connectors.md#95-비밀-숨기기
    """

    def __init__(
        self,
        *,
        url: str,
        publishable_key: str,
        session_path: str | os.PathLike[str],
        refresh_margin: timedelta = timedelta(seconds=60),
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._url = _check_url(url)
        self._key = _check_key(publishable_key)
        if not isinstance(session_path, str | os.PathLike):
            raise TypeError(f"session_path must be a path, got {type(session_path).__name__}")
        self._session_path = Path(session_path)
        self._refresh_margin = require_duration(refresh_margin, "refresh_margin")
        self._http = require_callable(http, "http") or urllib_http
        self._clock = require_callable(clock, "clock") or _utc_now
        self._session: _Session | None = None
        self._loaded = False
        # 지금 부르는 동안의 비밀번호와 이메일. 오류 글에서 가린다.
        self._secrets: tuple[str, ...] = ()

    @classmethod
    def from_env(
        cls,
        *,
        session_path: str | os.PathLike[str],
        lookup: Callable[[str], str | None] | None = None,
        environ: Mapping[str, str] | None = None,
        **options: object,
    ) -> "SupabaseAuth":
        """주소는 환경 변수 SUPABASE_URL, 키는 get_secret("SUPABASE_PUBLISHABLE_KEY")로 만든다.

        @doc: knowledge/semantic/design/Connectors.md#91-만들기
        """
        url = (os.environ if environ is None else environ).get(_URL_NAME, "").strip()
        if not url:
            raise AccountError(f"{_URL_NAME} is not set", kind=AccountFailure.CONFIG)
        if lookup is None:
            from roboframework.secrets import get_secret

            lookup = get_secret
        require_callable(lookup, "lookup")
        failure = None
        try:
            key = lookup(_KEY_NAME)
        except Exception as error:
            failure = type(error).__name__
        # 원인 예외의 글에 값이 있을 수 있으므로 이름만 넣고 잇지 않는다.
        if failure is not None:
            raise AccountError(f"cannot read {_KEY_NAME}: {failure}", kind=AccountFailure.CONFIG)
        if not isinstance(key, str) or not key.strip():
            raise AccountError(f"{_KEY_NAME} is not set", kind=AccountFailure.CONFIG)
        return cls(
            url=url,
            publishable_key=key.strip(),
            session_path=session_path,
            **options,  # type: ignore[arg-type]
        )

    def __repr__(self) -> str:
        return f"SupabaseAuth(url={self._url})"

    def sign_up(self, email: str, password: str) -> SignUpResult:
        """이메일과 비밀번호로 가입한다. 응답에 세션이 있으면 저장한다."""
        body = self._credentials(email, password)
        now = self._now()
        payload = self._call("POST", "signup", body, failure=AccountFailure.INVALID_INPUT)
        self._secrets = ()
        if isinstance(payload, dict) and "access_token" in payload:
            session = self._parse_session(payload, now, "signup")
            self._save(session)
            return SignUpResult(user=session.user, signed_in=True)
        raw = payload.get("user") if isinstance(payload, dict) and "user" in payload else payload
        return SignUpResult(user=self._parse_user(raw, "signup"), signed_in=False)

    def sign_in(self, email: str, password: str) -> AccountUser:
        """이메일과 비밀번호로 로그인하고 세션을 저장한다."""
        body = self._credentials(email, password)
        now = self._now()
        payload = self._call(
            "POST",
            "token?grant_type=password",
            body,
            failure=AccountFailure.INVALID_CREDENTIALS,
        )
        self._secrets = ()
        session = self._parse_session(payload, now, "sign in")
        self._save(session)
        return session.user

    def refresh(self) -> AccountUser:
        """저장된 갱신 토큰으로 새 세션을 받아 저장한다. 갱신이 거부되면 세션을 지운다."""
        session = self._require_session()
        now = self._now()
        try:
            payload = self._call(
                "POST",
                "token?grant_type=refresh_token",
                {"refresh_token": session.refresh_token},
                failure=AccountFailure.SESSION_EXPIRED,
            )
        except AccountError as error:
            if error.kind is AccountFailure.SESSION_EXPIRED:
                self._clear()
            raise
        new = self._parse_session(payload, now, "refresh")
        self._save(new)
        return new.user

    def access_token(self) -> str:
        """쓸 수 있는 접근 토큰. 만료가 가까우면 먼저 갱신한다."""
        session = self._require_session()
        if self._now() >= session.expires_at - self._refresh_margin:
            self.refresh()
            session = self._require_session()
        return session.access_token

    def current_user(self) -> AccountUser:
        """서버에 현재 사용자를 묻는다. 접근 토큰이 거부되면 한 번 갱신하고 다시 묻는다."""
        token = self.access_token()
        try:
            payload = self._call(
                "GET", "user", None, token=token, failure=AccountFailure.SESSION_EXPIRED
            )
        except AccountError as error:
            if error.kind is not AccountFailure.SESSION_EXPIRED:
                raise
            self.refresh()
            token = self._require_session().access_token
            payload = self._call(
                "GET", "user", None, token=token, failure=AccountFailure.SESSION_EXPIRED
            )
        return self._parse_user(payload, "user")

    def session_user(self) -> AccountUser | None:
        """세션 파일의 사용자. 서버를 부르지 않는다."""
        session = self._load()
        return None if session is None else session.user

    def sign_out(self) -> None:
        """서버에 로그아웃을 알리고 세션 파일을 지운다. 서버 호출이 실패해도 지운다."""
        session = self._load()
        if session is None:
            return
        try:
            self._call(
                "POST",
                "logout?scope=local",
                None,
                token=session.access_token,
                failure=AccountFailure.SESSION_EXPIRED,
            )
        except AccountError as error:
            _LOG.warning("sign out on the server failed: %s", error.kind)
        self._clear()

    def _credentials(self, email: str, password: str) -> dict[str, str]:
        if not isinstance(email, str):
            raise TypeError(f"email must be str, got {type(email).__name__}")
        if not isinstance(password, str):
            raise TypeError(f"password must be str, got {type(password).__name__}")
        email = email.strip()
        if _EMAIL.fullmatch(email) is None:
            raise ValueError("email must look like name@domain.tld")
        if not password:
            raise ValueError("password must not be empty")
        # 서버가 오류 글에 되돌려 보낼 수 있으므로 이메일도 이 호출 동안 가린다.
        self._secrets = (password, email)
        return {"email": email, "password": password}

    def _call(
        self,
        method: str,
        path: str,
        body: Mapping[str, object] | None,
        *,
        failure: AccountFailure,
        token: str | None = None,
    ) -> object:
        name = path.split("?", 1)[0]
        headers = {"apikey": self._key}
        if body is not None:
            headers["content-type"] = "application/json"
        if token is not None:
            headers["authorization"] = f"Bearer {token}"
        request = HttpRequest(
            method=method,
            url=f"{self._url}/auth/v1/{path}",
            headers=headers,
            body=None if body is None else json.dumps(body).encode(),
        )
        problem = None
        try:
            response = send_request(self._http, request, label=name, hide=self._hide)
        except MarketDataError as error:
            problem = (str(error), error.kind)
        if problem is not None:
            self._secrets = ()
            kind = (
                AccountFailure.TRANSIENT
                if problem[1] is FailureKind.TRANSIENT
                else AccountFailure.UNKNOWN
            )
            raise AccountError(self._hide(problem[0]), kind=kind)
        payload = _json(response.body)
        if 200 <= response.status < 300:
            _LOG.debug("%s answered %d", name, response.status)
            return payload
        error = self._error(name, response.status, payload, failure)
        self._secrets = ()
        _LOG.info("%s failed: HTTP %d %s", name, response.status, error.code or "")
        raise error

    def _error(
        self, name: str, status: int, payload: object, failure: AccountFailure
    ) -> AccountError:
        details = payload if isinstance(payload, dict) else {}
        code = _first_text(details, ("error_code", "code", "error"))
        message = _first_text(details, ("msg", "message", "error_description"))
        if code is not None and code in _CODE_KINDS:
            kind = _CODE_KINDS[code]
        elif status == 429:
            kind = AccountFailure.RATE_LIMIT
        elif status >= 500:
            kind = AccountFailure.TRANSIENT
        elif status in (400, 401, 403):
            kind = failure
        else:
            kind = AccountFailure.UNKNOWN
        text = " ".join(self._hide(part) for part in (code, message) if part)
        return AccountError(
            f"{name} failed: HTTP {status} {text}".rstrip(),
            kind=kind,
            status=status,
            code=None if code is None else self._hide(code),
        )

    def _parse_session(self, payload: object, now: datetime, what: str) -> _Session:
        problem = None
        try:
            if not isinstance(payload, dict):
                raise ValueError("body must be an object")
            access, refresh = payload.get("access_token"), payload.get("refresh_token")
            if not isinstance(access, str) or not access:
                raise ValueError("no access_token")
            if not isinstance(refresh, str) or not refresh:
                raise ValueError("no refresh_token")
            expires_in = payload.get("expires_in")
            if isinstance(expires_in, bool) or not isinstance(expires_in, int) or expires_in <= 0:
                raise ValueError("expires_in must be a positive integer")
            session = _Session(
                access_token=access,
                refresh_token=refresh,
                expires_at=now + timedelta(seconds=expires_in),
                user=_user(payload.get("user")),
            )
        except (ValueError, TypeError, KeyError) as error:
            problem = f"{type(error).__name__}: {error}"
        if problem is not None:
            raise AccountError(
                f"{what} returned a malformed session: {self._hide(problem)}",
                kind=AccountFailure.MALFORMED,
            )
        return session

    def _parse_user(self, payload: object, what: str) -> AccountUser:
        problem = None
        try:
            user = _user(payload)
        except (ValueError, TypeError, KeyError) as error:
            problem = f"{type(error).__name__}: {error}"
        if problem is not None:
            raise AccountError(
                f"{what} returned a malformed user: {self._hide(problem)}",
                kind=AccountFailure.MALFORMED,
            )
        return user

    def _require_session(self) -> _Session:
        session = self._load()
        if session is None:
            raise AccountError("not signed in", kind=AccountFailure.NOT_SIGNED_IN)
        return session

    def _load(self) -> _Session | None:
        if self._loaded:
            return self._session
        try:
            text = self._session_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            self._session, self._loaded = None, True
            return None
        except OSError as error:
            raise AccountError(
                f"cannot read the session: {type(error).__name__}", kind=AccountFailure.STORAGE
            ) from None
        problem = None
        try:
            session = _Session.from_json(json.loads(text))
        except (ValueError, TypeError, KeyError) as error:
            problem = type(error).__name__
        if problem is not None:
            raise AccountError(
                f"session file is malformed: {problem}", kind=AccountFailure.STORAGE
            )
        self._session, self._loaded = session, True
        return session

    def _save(self, session: _Session) -> None:
        try:
            write_private_file(self._session_path, session.to_json())
        except OSError as error:
            raise AccountError(
                f"cannot save the session: {type(error).__name__}", kind=AccountFailure.STORAGE
            ) from None
        self._session, self._loaded = session, True

    def _clear(self) -> None:
        try:
            self._session_path.unlink(missing_ok=True)
        except OSError as error:
            raise AccountError(
                f"cannot remove the session: {type(error).__name__}", kind=AccountFailure.STORAGE
            ) from None
        self._session, self._loaded = None, True

    def _hide(self, text: str) -> str:
        values: list[str] = [self._key, *self._secrets]
        if self._session is not None:
            values += [self._session.access_token, self._session.refresh_token]
        for value in sorted(values, key=len, reverse=True):
            if value:
                text = text.replace(value, "***")
        return text

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")


def _check_url(url: object) -> str:
    if not isinstance(url, str):
        raise TypeError(f"url must be str, got {type(url).__name__}")
    parts = urllib.parse.urlsplit(url.strip().rstrip("/"))
    local = parts.scheme == "http" and parts.hostname in _LOCAL_HOSTS
    if parts.scheme != "https" and not local:
        raise ValueError("url must use https (http only for localhost)")
    if not parts.hostname or parts.path or parts.query or parts.fragment or parts.username:
        raise ValueError("url must be a bare project address like https://<project>.supabase.co")
    return f"{parts.scheme}://{parts.netloc}"


def _check_key(key: object) -> str:
    key = require_secret(key, "publishable_key")
    if key.startswith(_SECRET_PREFIX) or _jwt_role(key) == "service_role":
        raise ValueError("publishable_key must be a publishable key, not a secret key")
    return key


def _jwt_role(key: str) -> str | None:
    """예전 키(JWT)의 role. JWT가 아니면 None."""
    parts = key.split(".")
    if len(parts) != 3:
        return None
    try:
        padded = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(padded))
    except (ValueError, binascii.Error):
        return None
    role = claims.get("role") if isinstance(claims, dict) else None
    return role if isinstance(role, str) else None


def _user(data: object) -> AccountUser:
    if not isinstance(data, dict):
        raise ValueError("user must be an object")
    user_id = data.get("id")
    if not isinstance(user_id, str):
        raise ValueError("user has no id")
    email = data.get("email")
    return AccountUser(
        id=user_id,
        email=email if isinstance(email, str) and email else None,
        email_confirmed_at=_time(data.get("email_confirmed_at")),
        created_at=_time(data.get("created_at")),
    )


def _user_json(user: AccountUser) -> dict[str, object]:
    return {
        "id": user.id,
        "email": user.email,
        "email_confirmed_at": None
        if user.email_confirmed_at is None
        else user.email_confirmed_at.isoformat(),
        "created_at": None if user.created_at is None else user.created_at.isoformat(),
    }


def _time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(_FRACTION.sub(r"\1", value))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() is not None else None


def _json(body: bytes) -> object:
    try:
        return json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None


def _first_text(details: Mapping[str, object], names: Iterable[str]) -> str | None:
    for name in names:
        value = details.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _utc_now() -> datetime:
    return datetime.now(UTC)
