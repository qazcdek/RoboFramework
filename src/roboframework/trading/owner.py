"""계좌 폴더의 투자 이력을 올리는 회원 하나를 정하고 확인한다.

@doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
"""

import contextlib
import json
import os
import tempfile
from datetime import datetime

from roboframework.market import require_aware
from roboframework.trading.accounts import AccountPaths


class OwnerError(Exception):
    """회원 파일을 읽거나 쓰지 못했거나, 다른 회원이다. 글에 사용자 ID와 이메일이 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """

    def __init__(self, message: str, *, other_user: bool = False) -> None:
        super().__init__(message)
        self.other_user = other_user


def owner_of(paths: AccountPaths) -> str | None:
    """계좌 폴더의 회원 사용자 ID. 정해지지 않았으면 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    path = paths.owner_file
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise OwnerError(f"{path.name} cannot be read") from None
    user_id = content.get("user_id") if isinstance(content, dict) else None
    if not isinstance(user_id, str) or not user_id:
        raise OwnerError(f"{path.name} has a wrong shape")
    return user_id


def check_owner(paths: AccountPaths, user_id: str, *, at: datetime) -> bool:
    """회원이 정해지지 않았으면 user_id로 정하고, 같으면 참, 다르면 OwnerError다.

    @doc: knowledge/semantic/design/EngineTrading.md#977-계좌-폴더의-회원
    """
    require_aware(at, "at")
    if not isinstance(user_id, str) or not user_id:
        raise ValueError("user_id must be a non-empty string")
    owner = owner_of(paths)
    if owner is None:
        if _bind(paths, user_id, at):
            return True
        owner = owner_of(paths)
    if owner != user_id:
        raise OwnerError(
            f"this account folder uploads for another member; remove {paths.owner_file.name} by hand to change it",
            other_user=True,
        )
    return True


def _bind(paths: AccountPaths, user_id: str, at: datetime) -> bool:
    """회원 파일을 새로 만든다. 그 사이 다른 프로세스가 만들었으면 거짓이다."""
    path = paths.owner_file
    text = json.dumps({"user_id": user_id, "bound_at": at.isoformat()})
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    except OSError:
        raise OwnerError(f"{path.name} cannot be written") from None
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.chmod(temporary, 0o600)
        try:
            # link는 이미 있으면 실패하므로 두 프로세스가 함께 정해도 하나만 남는다.
            os.link(temporary, path)
        except FileExistsError:
            return False
        except OSError:
            raise OwnerError(f"{path.name} cannot be written") from None
        return True
    finally:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
