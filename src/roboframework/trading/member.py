"""로그인·가입·로그아웃의 회원 확인. 명령줄과 엔진 API가 함께 쓴다.

@doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
"""

import contextlib
import fcntl
import json
import os
import re
import secrets
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from roboframework.accounts import AccountError, AccountFailure, AccountUser, SupabaseAuth
from roboframework.marketdata.files import write_private_file
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.owner import OwnerError, check_owner, owner_of

# 앞부분 하나, @ 하나, 빈 칸 없는 점으로 나뉜 도메인.
_EMAIL = re.compile(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+")
_SIGN_IN_MARK = ".signin-"
_LOCK_TIMEOUT = 120.0


@dataclass(frozen=True, slots=True, kw_only=True)
class SignedIn:
    """로그인한 회원과, 이번 로그인으로 계좌 폴더의 주인이 새로 정해졌는지.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """

    user: AccountUser
    owner_newly_bound: bool


def require_email(email: object) -> str:
    """이메일 모양이 아니면 ValueError다. 글에 이메일을 넣지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    if not isinstance(email, str) or not _EMAIL.fullmatch(email):
        raise ValueError("email is not an email address")
    return email


def bind_signed_in(paths: AccountPaths, auth: SupabaseAuth, *, at: datetime) -> bool:
    """주인 파일이 없고 세션에 회원이 있으면 그 회원을 주인으로 정한다. 새로 정했으면 참이다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    if owner_of(paths) is not None:
        return False
    try:
        user = auth.session_user()
    except AccountError:
        # 읽지 못하는 세션은 정할 회원을 모른다.
        return False
    if user is None:
        return False
    check_owner(paths, user.id, at=at)
    return True


def remove_stale_sign_ins(target: Path) -> int:
    """로그인 도중 죽어 남은 임시 세션 파일을 지우고 지운 수를 돌려준다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    prefix = f".{target.name}{_SIGN_IN_MARK}"
    removed = 0
    try:
        candidates = list(target.parent.iterdir())
    except OSError:
        return 0
    for path in candidates:
        if path.name.startswith(prefix) and not path.is_dir():
            with contextlib.suppress(OSError):
                path.unlink()
                removed += 1
    return removed


@contextlib.contextmanager
def session_lock(target: Path, *, timeout: float = _LOCK_TIMEOUT) -> Iterator[None]:
    """세션 파일 옆 .<이름>.lock의 flock 잠금. 로그인, 로그아웃, 저절로 다시 로그인하기가 함께 잡는다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    lock = target.with_name(f".{target.name}.lock")
    try:
        lock.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        raise AccountError("session lock cannot be opened", kind=AccountFailure.STORAGE) from None
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise AccountError("the session lock is held too long", kind=AccountFailure.STORAGE) from None
                time.sleep(0.05)
        yield
    finally:
        os.close(descriptor)


def auto_sign_in_marks(paths: AccountPaths) -> dict[str, dict[str, str]]:
    """저절로 다시 로그인하기를 멈춘 까닭들. 없거나 읽지 못하면 빈 사전이다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    try:
        content = json.loads(paths.auto_sign_in_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    if not isinstance(content, dict):
        return {}
    return {name: value for name, value in content.items() if isinstance(value, dict)}


def mark_auto_sign_in(paths: AccountPaths, name: str, record: dict[str, str] | None) -> None:
    """까닭 하나를 남기거나(record) 지운다(None). 남은 것이 없으면 파일을 지운다.

    @doc: knowledge/semantic/design/EngineTrading.md#978-저절로-다시-로그인하기
    """
    marks = auto_sign_in_marks(paths)
    if record is None:
        if name not in marks and not paths.auto_sign_in_file.exists():
            return
        marks.pop(name, None)
    else:
        marks[name] = record
    try:
        if marks:
            write_private_file(paths.auto_sign_in_file, json.dumps(marks, sort_keys=True))
        else:
            paths.auto_sign_in_file.unlink(missing_ok=True)
    except OSError:
        raise AccountError("the auto sign-in file cannot be written", kind=AccountFailure.STORAGE) from None


def sign_out_member(paths: AccountPaths, auth: SupabaseAuth, target: Path, *, at: datetime) -> None:
    """잠금을 잡고 세션의 회원을 주인으로 정한 뒤, 사람이 로그아웃했다고 남기고 로그아웃한다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    with session_lock(target):
        bind_signed_in(paths, auth, at=at)
        mark_auto_sign_in(paths, "signed_out_by_user", {"at": at.isoformat()})
        auth.sign_out()


def sign_in_member(
    paths: AccountPaths,
    make_auth: Callable[[Path], SupabaseAuth],
    target: Path,
    email: str,
    password: str,
    *,
    at: datetime,
    locked: bool = False,
) -> SignedIn:
    """임시 세션 파일로 로그인하고, 계좌 폴더의 회원이 맞을 때만 세션 파일로 바꿔 넣는다.

    잠금을 이미 잡았으면 locked=True로 부른다. 성공하면 저절로 로그인을 멈춘 까닭을 지운다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    require_email(email)
    if not locked:
        with session_lock(target):
            return sign_in_member(paths, make_auth, target, email, password, at=at, locked=True)
    remove_stale_sign_ins(target)
    owner = owner_of(paths)
    baseline = owner if owner is not None else _session_member(make_auth(target))
    temporary = target.with_name(f".{target.name}{_SIGN_IN_MARK}{secrets.token_hex(8)}")
    try:
        pending = make_auth(temporary)
        user = pending.sign_in(email, password)
        if baseline is not None and user.id != baseline:
            # 받은 세션을 서버에서 끝내고 지운다. 지금 세션 파일은 건드리지 않는다.
            pending.sign_out()
            raise OwnerError("this account folder belongs to another member", other_user=True)
        try:
            check_owner(paths, user.id, at=at)
            try:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.replace(temporary, target)
            except OSError:
                raise AccountError("session file cannot be written", kind=AccountFailure.STORAGE) from None
        except (OwnerError, AccountError):
            # 진 쪽이거나 바꿔 넣지 못했으면 받은 세션을 서버에서 끝낸다.
            end_session(pending)
            raise
    finally:
        with contextlib.suppress(OSError):
            temporary.unlink()
    mark_auto_sign_in(paths, "signed_out_by_user", None)
    mark_auto_sign_in(paths, "wrong_password", None)
    return SignedIn(user=user, owner_newly_bound=owner is None)


def end_session(pending: SupabaseAuth) -> None:
    """받았지만 쓰지 않을 세션을 서버에서 끝내고 그 임시 파일을 지운다. 실패해도 조용히 넘어간다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    with contextlib.suppress(AccountError, OSError):
        pending.sign_out()


def _session_member(auth: SupabaseAuth) -> str | None:
    try:
        current = auth.session_user()
    except AccountError:
        # 읽지 못하는 세션 파일은 기준으로 삼지 않는다(새 로그인이 바꿔 넣는다).
        return None
    return None if current is None else current.id
