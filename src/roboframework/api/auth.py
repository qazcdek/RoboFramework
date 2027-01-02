"""엔진 API의 회원 로그인 경로: 상태, 가입, 로그인, 로그아웃.

@doc: knowledge/semantic/design/EngineApi.md#28-get-v1authsession
@doc: knowledge/semantic/design/EngineApi.md#212-로그인-오류
"""

import contextlib
import json
import logging
import os
import secrets
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from roboframework.accounts import AccountError, AccountFailure, AccountUser, SupabaseAuth
from roboframework.api.settings import ApiSettings
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.member import (
    bind_signed_in,
    end_session,
    mark_auto_sign_in,
    remove_stale_sign_ins,
    require_email,
    session_lock,
    sign_in_member,
    sign_out_member,
)
from roboframework.trading.owner import OwnerError, check_owner, owner_of

_LOG = logging.getLogger(__name__)
_FIELD_LIMIT = 1000

# AccountFailure → (HTTP, 코드, 고정된 글). 서버의 글은 싣지 않는다.
_FAILURES: dict[AccountFailure, tuple[int, str, str]] = {
    AccountFailure.INVALID_CREDENTIALS: (400, "invalid_credentials", "the email or password is wrong"),
    AccountFailure.WEAK_PASSWORD: (400, "weak_password", "the password is too weak for the server"),
    AccountFailure.INVALID_INPUT: (400, "invalid_input", "the server did not accept the email"),
    AccountFailure.EMAIL_NOT_CONFIRMED: (403, "email_not_confirmed", "open the confirmation mail first"),
    AccountFailure.SIGNUP_DISABLED: (403, "signup_disabled", "the project does not allow sign-up"),
    AccountFailure.USER_EXISTS: (409, "user_exists", "an account with this email already exists"),
    AccountFailure.RATE_LIMIT: (429, "rate_limited", "too many requests; try again later"),
    AccountFailure.STORAGE: (500, "session_storage", "the session file cannot be read or written"),
    AccountFailure.TRANSIENT: (503, "supabase_unreachable", "Supabase cannot be reached"),
    AccountFailure.CONFIG: (503, "not_configured", "SUPABASE_URL or SUPABASE_PUBLISHABLE_KEY is not set"),
}
_UNKNOWN = (502, "supabase_error", "Supabase answered in an unexpected way")
_OTHER_USER = (409, "other_user", "this account folder belongs to another member")


class _Refused(Exception):
    def __init__(self, failure: tuple[int, str, str]) -> None:
        super().__init__(failure[1])
        self.failure = failure


def mask_email(email: str | None) -> str | None:
    """첫 글자와 @ 뒤만 남긴다(a***@example.com).

    @doc: knowledge/semantic/design/EngineApi.md#28-get-v1authsession
    """
    if not email or "@" not in email:
        return None
    local, _, domain = email.rpartition("@")
    return f"{local[:1]}***@{domain}"


class AuthRoutes:
    """로그인 경로를 앱에 단다. Supabase Auth 연결과 계좌 폴더의 회원 파일을 쓴다.

    @doc: knowledge/semantic/design/EngineApi.md#5-패키지-구조
    """

    def __init__(
        self,
        settings: ApiSettings,
        clock: Callable[[], datetime],
        *,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        lookup: Callable[[str], str | None] | None = None,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._http = http
        self._lookup = lookup
        self._paths = AccountPaths(settings.trading_dir)
        self._lock = threading.Lock()
        # 로그인 도중 죽어 남은 토큰 임시 파일을 켤 때 지운다.
        remove_stale_sign_ins(settings.supabase_session_file)

    def attach(self, app: FastAPI) -> None:
        """2.8~2.11의 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#28-get-v1authsession
        """

        @app.get("/v1/auth/session")
        async def session() -> dict[str, Any]:
            return await run_in_threadpool(self._guarded, self.session)

        @app.post("/v1/auth/sign-in")
        async def sign_in(request: Request) -> Any:
            return await self._with_credentials(request, self.sign_in)

        @app.post("/v1/auth/sign-up")
        async def sign_up(request: Request) -> Any:
            return await self._with_credentials(request, self.sign_up)

        @app.post("/v1/auth/sign-out")
        async def sign_out() -> Any:
            return await self._answer(self.sign_out)

    async def _with_credentials(self, request: Request, action: Callable[..., dict[str, Any]]) -> Any:
        try:
            email, password = await _credentials(request)
        except _Refused as refused:
            return _refusal(refused)
        return await self._answer(action, email, password)

    async def _answer(self, action: Callable[..., dict[str, Any]], *args: str) -> Any:
        try:
            return await run_in_threadpool(self._guarded, action, *args)
        except _Refused as refused:
            return _refusal(refused)

    def _guarded(self, action: Callable[..., dict[str, Any]], *args: str) -> dict[str, Any]:
        with self._lock:
            try:
                return action(*args)
            except AccountError as error:
                _LOG.info("auth %s failed: %s", action.__name__, error.kind)
                raise _Refused(_FAILURES.get(error.kind, _UNKNOWN)) from None
            except OwnerError as error:
                _LOG.info("auth %s refused: owner file", action.__name__)
                if error.other_user:
                    raise _Refused(_OTHER_USER) from None
                raise _Refused((500, "session_storage", "the account folder's member file cannot be used")) from None

    def session(self) -> dict[str, Any]:
        """세션 파일과 회원 파일로 로그인 상태를 답한다. 서버를 부르지 않는다.

        @doc: knowledge/semantic/design/EngineApi.md#28-get-v1authsession
        """
        answer: dict[str, Any] = {
            "status": "signed_out",
            "problem": None,
            "email": None,
            "email_confirmed": None,
            "owner_bound": False,
            "owner_matches": None,
            "uploads": "off",
        }
        owner_problem = None
        try:
            owner = owner_of(self._paths)
        except OwnerError as error:
            owner, owner_problem = None, str(error)
        answer["owner_bound"] = owner is not None
        try:
            auth = self._auth(self._settings.supabase_session_file)
        except AccountError as error:
            return {**answer, "status": "not_configured", "problem": _config_problem(error)}
        try:
            user = auth.session_user()
        except AccountError:
            return {**answer, "status": "broken", "problem": "the session file cannot be read"}
        if user is None:
            return {**answer, "problem": owner_problem}
        matches = None if owner is None else owner == user.id
        uploads = "on" if owner_problem is None and matches is not False else "off"
        return {
            **answer,
            "status": "signed_in",
            "problem": owner_problem,
            "email": mask_email(user.email),
            "email_confirmed": user.email_confirmed,
            "owner_matches": matches,
            "uploads": uploads,
        }

    def sign_in(self, email: str, password: str) -> dict[str, Any]:
        """임시 세션 파일로 로그인하고, 회원이 맞을 때만 세션 파일로 바꿔 넣는다.

        @doc: knowledge/semantic/design/EngineApi.md#29-post-v1authsign-in
        """
        signed = sign_in_member(
            self._paths, self._auth, self._settings.supabase_session_file, email, password, at=self._clock()
        )
        return {
            "status": "ok",
            "email": mask_email(signed.user.email),
            "email_confirmed": signed.user.email_confirmed,
            "owner_bound": True,
            "owner_newly_bound": signed.owner_newly_bound,
        }

    def sign_up(self, email: str, password: str) -> dict[str, Any]:
        """가입한다. 계좌 폴더의 회원이 이미 있으면 서버를 부르지 않고 거부한다.

        @doc: knowledge/semantic/design/EngineApi.md#210-post-v1authsign-up
        """
        target = self._settings.supabase_session_file
        remove_stale_sign_ins(target)
        # 지금 세션의 회원을 먼저 주인으로 정한다. 주인이 있으면 서버를 부르지 않는다.
        bind_signed_in(self._paths, self._auth(target), at=self._clock())
        if owner_of(self._paths) is not None:
            raise OwnerError("another member", other_user=True)
        temporary = _temporary(target)
        try:
            pending = self._auth(temporary)
            result = pending.sign_up(email, password)
            if result.signed_in:
                self._accept(pending, result.user, temporary, target)
        finally:
            with contextlib.suppress(OSError):
                temporary.unlink()
        return {
            "status": "ok",
            "signed_in": result.signed_in,
            "needs_confirmation": not result.signed_in,
            "email": mask_email(result.user.email),
            "owner_bound": owner_of(self._paths) is not None,
        }

    def sign_out(self) -> dict[str, Any]:
        """서버에 로그아웃을 알리고 세션 파일을 지운다. 설정이 없어도 파일은 지운다.

        @doc: knowledge/semantic/design/EngineApi.md#211-post-v1authsign-out
        """
        target = self._settings.supabase_session_file
        try:
            auth = self._auth(target)
        except AccountError:
            # 세션의 회원을 읽어 정할 수 없으므로, 정할 일이 남았으면 지우지 않는다.
            if owner_of(self._paths) is None and target.exists():
                raise
            with session_lock(target):
                mark_auto_sign_in(self._paths, "signed_out_by_user", {"at": self._clock().isoformat()})
                try:
                    target.unlink(missing_ok=True)
                except OSError:
                    raise AccountError("session file", kind=AccountFailure.STORAGE) from None
            return {"status": "ok", "signed_in": False}
        # 세션을 지우기 전에 그 회원을 주인으로 정한다. 정하지 못하면(OwnerError) 로그아웃하지 않는다.
        sign_out_member(self._paths, auth, target, at=self._clock())
        return {"status": "ok", "signed_in": False}

    def _accept(self, pending: SupabaseAuth, user: AccountUser, temporary: Path, target: Path) -> None:
        try:
            check_owner(self._paths, user.id, at=self._clock())
            try:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.replace(temporary, target)
            except OSError:
                raise AccountError("session file", kind=AccountFailure.STORAGE) from None
        except (OwnerError, AccountError):
            # 진 쪽이거나 바꿔 넣지 못했으면 받은 세션을 서버에서 끝낸다.
            end_session(pending)
            raise

    def _auth(self, session_path: Path) -> SupabaseAuth:
        environ = {"SUPABASE_URL": self._settings.supabase_url or ""}
        try:
            return SupabaseAuth.from_env(
                session_path=session_path, lookup=self._lookup, environ=environ, http=self._http, clock=self._clock
            )
        except ValueError:
            raise AccountError("SUPABASE_URL or the publishable key is not valid", kind=AccountFailure.CONFIG) from None


def _refusal(refused: _Refused) -> JSONResponse:
    status, code, message = refused.failure
    return JSONResponse(status_code=status, content={"error": {"code": code, "message": message}})


def _temporary(target: Path) -> Path:
    return target.with_name(f".{target.name}.signin-{secrets.token_hex(8)}")


def _config_problem(error: AccountError) -> str:
    # from_env의 글은 빠진 이름만 담는다.
    return str(error)


async def _credentials(request: Request) -> tuple[str, str]:
    body = await request.body()
    try:
        content = json.loads(body) if body.strip() else None
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise _Refused((400, "bad_request", "body must be JSON")) from None
    if not isinstance(content, dict):
        raise _Refused((400, "bad_request", "body must be a JSON object with email and password"))
    email, password = content.get("email"), content.get("password")
    for name, value in (("email", email), ("password", password)):
        if not isinstance(value, str) or not value or len(value) > _FIELD_LIMIT:
            raise _Refused((400, "bad_request", f"{name} must be text of 1 to {_FIELD_LIMIT} characters"))
    try:
        require_email(email)
    except ValueError:
        raise _Refused((400, "bad_request", "email is not an email address")) from None
    return email, password
