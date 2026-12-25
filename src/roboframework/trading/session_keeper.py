"""회원 계정의 세션을 갖추고, 풀렸으면 저장된 이메일·비밀번호로 저절로 다시 로그인한다.

@doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
"""

import enum
import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from roboframework.accounts import AccountError, AccountFailure, SupabaseAuth
from roboframework.secrets import SecretError, SecretPaths
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.member import (
    auto_sign_in_marks,
    bind_signed_in,
    mark_auto_sign_in,
    session_lock,
    sign_in_member,
)
from roboframework.trading.owner import OwnerError, owner_of

_LOG = logging.getLogger(__name__)
_EMAIL_NAME = "SUPABASE_EMAIL"
_PASSWORD_NAME = "SUPABASE_PASSWORD"
_SIGNED_OUT = "signed_out_by_user"
_WRONG = "wrong_password"
_GONE = (AccountFailure.NOT_SIGNED_IN, AccountFailure.SESSION_EXPIRED)
_RETRY_LATER = (AccountFailure.TRANSIENT, AccountFailure.RATE_LIMIT, AccountFailure.UNKNOWN, AccountFailure.MALFORMED)


class SessionStatus(enum.StrEnum):
    """check-session과 sync가 내는 로그인 상태.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """

    OK = "ok"
    RENEWED = "renewed"
    SIGNED_IN_AGAIN = "signed_in_again"
    SIGNED_OUT_BY_USER = "signed_out_by_user"
    NEEDS_PASSWORD = "needs_password"
    WRONG_PASSWORD = "wrong_password"
    OTHER_USER = "other_user"
    UNREACHABLE = "unreachable"
    NOT_CONFIGURED = "not_configured"

    @property
    def usable(self) -> bool:
        """올리기를 이어 갈 수 있는 상태(ok, renewed, signed_in_again)인지.

        @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
        """
        return self in (SessionStatus.OK, SessionStatus.RENEWED, SessionStatus.SIGNED_IN_AGAIN)


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionCheck:
    """상태와 고정된 글. 글에 이메일, 비밀번호, 토큰, 사용자 ID가 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """

    status: SessionStatus
    detail: str


_DETAILS = {
    SessionStatus.OK: "the session is usable",
    SessionStatus.RENEWED: "the session was renewed",
    SessionStatus.SIGNED_IN_AGAIN: "signed in again with the stored email and password",
    SessionStatus.SIGNED_OUT_BY_USER: "a person signed out; run sign-in to resume",
    SessionStatus.NEEDS_PASSWORD: "no usable session; run sign-in or store SUPABASE_EMAIL and SUPABASE_PASSWORD",
    SessionStatus.WRONG_PASSWORD: "the stored password was refused; change SUPABASE_PASSWORD or run sign-in",
    SessionStatus.OTHER_USER: "this account folder uploads for another member",
    SessionStatus.UNREACHABLE: "Supabase cannot be reached now; it is tried again next time",
    SessionStatus.NOT_CONFIGURED: "SUPABASE_URL or SUPABASE_PUBLISHABLE_KEY is not set",
}


_UNRECORDED = (
    "the stored password was refused, but this could not be recorded in the account folder; "
    "it is sent once more at the next check"
)


def _check(status: SessionStatus, detail: str | None = None) -> SessionCheck:
    return SessionCheck(status=status, detail=detail or _DETAILS[status])


def password_stamp(environ: Mapping[str, str]) -> str | None:
    """저장된 비밀번호가 바뀌었는지 알 표지. 보관소 항목의 논스이고 비밀번호에서 나오지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    try:
        store = SecretPaths.from_env(environ).store_file
        document = json.loads(store.read_text(encoding="utf-8"))
        nonce = document["entries"][_PASSWORD_NAME]["nonce"]
    except (OSError, ValueError, KeyError, TypeError, UnicodeDecodeError):
        return None
    return f"store:{nonce}" if isinstance(nonce, str) and nonce else None


def stored_credentials(lookup: Callable[[str], str | None]) -> tuple[str | None, str | None]:
    """키 보관소의 SUPABASE_EMAIL, SUPABASE_PASSWORD. 없거나 읽지 못하면 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    values = []
    for name in (_EMAIL_NAME, _PASSWORD_NAME):
        try:
            value = lookup(name)
        except (SecretError, OSError, ValueError):
            # 보관소 오류의 글은 쓰지 않는다. 없는 것으로 보고 needs_password가 된다.
            value = None
        values.append(value.strip() if isinstance(value, str) and value.strip() else None)
    return values[0], values[1]


def keep_session(
    paths: AccountPaths,
    make_auth: Callable[[Path], SupabaseAuth],
    target: Path,
    *,
    credentials: Callable[[], tuple[str | None, str | None]],
    password_stamp: Callable[[], str | None],
    at: datetime,
    ask_server: bool,
) -> SessionCheck:
    """세션을 쓸 수 있게 하고, 없거나 거부되었으면 저장된 이메일·비밀번호로 한 번 다시 로그인한다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    try:
        make_auth(target)
    except AccountError as error:
        if error.kind is AccountFailure.CONFIG:
            return _check(SessionStatus.NOT_CONFIGURED)
        raise
    try:
        with session_lock(target):
            return _keep(paths, make_auth, target, credentials, password_stamp, at, ask_server)
    except OwnerError as error:
        if error.other_user:
            return _check(SessionStatus.OTHER_USER)
        # OwnerError의 글은 파일 이름과 까닭만 담는다.
        return _check(SessionStatus.UNREACHABLE, str(error))
    except AccountError as error:
        if error.kind is AccountFailure.STORAGE:
            return _check(SessionStatus.UNREACHABLE, f"{target.name} or the account folder cannot be written")
        _LOG.info("session check failed: %s", error.kind)
        return _check(SessionStatus.UNREACHABLE)


def _keep(
    paths: AccountPaths,
    make_auth: Callable[[Path], SupabaseAuth],
    target: Path,
    credentials: Callable[[], tuple[str | None, str | None]],
    stamp: Callable[[], str | None],
    at: datetime,
    ask_server: bool,
) -> SessionCheck:
    # 잠금을 기다리는 사이 다른 프로세스가 바꿨을 수 있으므로 잠근 뒤 새로 만든다.
    auth = make_auth(target)
    try:
        bind_signed_in(paths, auth, at=at)
        present = auth.session_user() is not None
    except AccountError:
        present = False  # 깨진 세션 파일은 없는 것으로 보고 새 로그인이 바꿔 넣는다.
    if present:
        before = _content(target)
        try:
            user = auth.current_user() if ask_server else None
            if not ask_server:
                auth.access_token()
        except AccountError as error:
            if error.kind in _RETRY_LATER:
                return _check(SessionStatus.UNREACHABLE)
            if error.kind not in _GONE:
                raise
        else:
            owner = owner_of(paths)
            member = user if user is not None else auth.session_user()
            if member is not None and owner is not None and member.id != owner:
                return _check(SessionStatus.OTHER_USER)
            renewed = _content(target) != before
            return _check(SessionStatus.RENEWED if renewed else SessionStatus.OK)
    return _sign_in_again(paths, make_auth, target, credentials, stamp, at)


def _sign_in_again(
    paths: AccountPaths,
    make_auth: Callable[[Path], SupabaseAuth],
    target: Path,
    credentials: Callable[[], tuple[str | None, str | None]],
    stamp: Callable[[], str | None],
    at: datetime,
) -> SessionCheck:
    marks = auto_sign_in_marks(paths)
    if _SIGNED_OUT in marks:
        return _check(SessionStatus.SIGNED_OUT_BY_USER)
    if owner_of(paths) is None:
        # 주인도 세션도 없으면 누구로 들어갈지 사람이 정한다.
        return _check(SessionStatus.NEEDS_PASSWORD, "no member owns this account folder yet; run sign-in")
    email, password = credentials()
    if not email or not password:
        return _check(SessionStatus.NEEDS_PASSWORD)
    current = stamp()
    wrong = marks.get(_WRONG)
    if wrong is not None and (current is None or wrong.get("password_stamp") == current):
        return _check(SessionStatus.WRONG_PASSWORD)
    try:
        sign_in_member(paths, make_auth, target, email, password, at=at, locked=True)
    except ValueError:
        return _check(SessionStatus.NEEDS_PASSWORD, "SUPABASE_EMAIL is not an email address")
    except AccountError as error:
        if error.kind is AccountFailure.INVALID_CREDENTIALS:
            record = {"at": at.isoformat()}
            if current is not None:
                record["password_stamp"] = current
            _LOG.info("automatic sign-in refused: wrong password")
            try:
                mark_auto_sign_in(paths, _WRONG, record)
            except AccountError:
                return _check(SessionStatus.WRONG_PASSWORD, _UNRECORDED)
            return _check(SessionStatus.WRONG_PASSWORD)
        if error.kind is AccountFailure.EMAIL_NOT_CONFIRMED:
            return _check(SessionStatus.NEEDS_PASSWORD, "the stored account has not confirmed its email")
        if error.kind in _RETRY_LATER:
            return _check(SessionStatus.UNREACHABLE)
        raise
    _LOG.info("signed in again automatically")
    return _check(SessionStatus.SIGNED_IN_AGAIN)


def _content(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None
