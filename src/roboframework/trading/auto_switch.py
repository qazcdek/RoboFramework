"""자동 투자 스위치: 앞으로 매일의 새 매매를 할지. 긴급 정지와 다른 평소의 설정이다.

@doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
"""

import json
import os
import unicodedata
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from roboframework.broker import AccountMode
from roboframework.market import require_aware
from roboframework.marketdata.files import write_private_file
from roboframework.trading import terminal
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import JournalError, OrderJournal

# 스위치를 바꾸는 곳. @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
CHANGED_BY = ("app", "telegram", "command")
# 까닭의 최대 글자 수. @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
REASON_LIMIT = 200
LINK_REFUSAL = "auto_trading.json is a symbolic link"


@dataclass(frozen=True, slots=True, kw_only=True)
class AutoSwitch:
    """스위치의 상태. problem이 있으면 파일이 망가져 꺼짐으로 본 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """

    enabled: bool
    changed_at: datetime | None = None
    changed_by: str | None = None
    reason: str | None = None
    problem: str | None = None

    def as_json(self) -> dict[str, Any]:
        """엔진 API의 응답 모양.

        @doc: knowledge/semantic/design/EngineApi.md#219-get-v1auto-trading
        """
        return {
            "enabled": self.enabled,
            "changed_at": None if self.changed_at is None else self.changed_at.isoformat(),
            "changed_by": self.changed_by,
            "reason": self.reason,
            "problem": self.problem,
        }


class AutoSwitchError(Exception):
    """스위치를 바꾸지 못함. code는 live_account 또는 unwritable이다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def read_auto_switch(
    paths: AccountPaths, account: AccountMode = AccountMode.PAPER, *, reject_link: bool = False,
) -> AutoSwitch:
    """스위치를 읽는다. 파일이 없으면 모의는 켜짐, 실전은 꺼짐이고, 읽지 못하거나 모양이 틀리면 꺼짐과 까닭이다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    path = paths.auto_trading_file
    try:
        if reject_link and path.is_symlink():
            return _broken(LINK_REFUSAL)
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return AutoSwitch(enabled=account is AccountMode.PAPER)
    except (OSError, UnicodeDecodeError) as error:
        return _broken(f"{path.name} cannot be read: {type(error).__name__}")
    try:
        content = json.loads(text)
    except (ValueError, RecursionError):
        return _broken(f"{path.name} is not JSON")
    problem = _shape_problem(content)
    if problem is not None:
        return _broken(f"{path.name} {problem}")
    return AutoSwitch(
        enabled=content["enabled"],
        changed_at=datetime.fromisoformat(content["changed_at"]),
        changed_by=content["changed_by"],
        reason=content.get("reason"),
    )


def set_auto_switch(
    paths: AccountPaths,
    *,
    enabled: bool,
    by: str,
    reason: str | None,
    at: datetime,
    account: AccountMode = AccountMode.PAPER,
    reject_link: bool = False,
) -> AutoSwitch:
    """스위치를 원자적으로 쓴다. 이미 그 상태면 쓰지 않는다. 실전 계좌에서 켜기는 늘 거부한다(turn_on_live_switch).

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    if not isinstance(enabled, bool):
        raise TypeError(f"enabled must be bool, got {type(enabled).__name__}")
    if by not in CHANGED_BY:
        raise ValueError(f"by must be one of {', '.join(CHANGED_BY)}")
    require_reason(reason)
    require_aware(at, "at")
    if enabled:
        try:
            mode = account_mode(paths)
        except JournalError as error:
            raise AutoSwitchError("unwritable", f"the order journal cannot be read, so not turned on: {error}") from None
        # account.json은 실전의 폴더에만 있다. 기록에 받아들인 줄이 아직 없어도 켜지 않는다.
        is_live = account is not AccountMode.PAPER or os.path.lexists(paths.account_file)
        if is_live or mode not in (None, "paper"):
            raise AutoSwitchError("live_account", "refusing to turn on auto trading for a live account")
    return _switch(paths, account, enabled=enabled, by=by, reason=reason, at=at, reject_link=reject_link)


def turn_on_live_switch(paths: AccountPaths, *, reason: str | None, at: datetime) -> AutoSwitch:
    """실전의 스위치를 켠다. 조건을 모두 본 `auto on` 명령만 부른다. 터미널이 아니면 여기서도 거부한다.

    @doc: knowledge/semantic/design/EngineLive.md#35-실전의-자동-투자-켜기
    """
    if not terminal.is_terminal():
        raise AutoSwitchError("live_account", "refusing to turn on auto trading for a live account without a terminal")
    require_reason(reason)
    require_aware(at, "at")
    return _switch(paths, AccountMode.LIVE, enabled=True, by="command", reason=reason, at=at)


def _switch(
    paths: AccountPaths, account: AccountMode, *, enabled: bool, by: str, reason: str | None, at: datetime,
    reject_link: bool = False,
) -> AutoSwitch:
    current = read_auto_switch(paths, account, reject_link=reject_link)
    if reject_link and current.problem == LINK_REFUSAL:
        raise AutoSwitchError("unwritable", LINK_REFUSAL)
    if current.problem is None and current.enabled == enabled:
        return current
    content = {"enabled": enabled, "changed_at": at.isoformat(), "changed_by": by, "reason": reason}
    try:
        paths.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        write_private_file(paths.auto_trading_file, json.dumps(content, ensure_ascii=False, sort_keys=True) + "\n")
    except OSError as error:
        raise AutoSwitchError(
            "unwritable", f"{paths.auto_trading_file.name} cannot be written: {type(error).__name__}"
        ) from None
    return AutoSwitch(enabled=enabled, changed_at=at, changed_by=by, reason=reason)


def require_reason(reason: object) -> str | None:
    """까닭은 None이거나 200자 이하이고 제어 문자가 없는 글이다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    if reason is None:
        return None
    if not isinstance(reason, str):
        raise TypeError(f"reason must be str or None, got {type(reason).__name__}")
    if len(reason) > REASON_LIMIT:
        raise ValueError(f"reason must be at most {REASON_LIMIT} characters")
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in reason):
        raise ValueError("reason must not have control characters")
    return reason


def account_mode(paths: AccountPaths) -> str | None:
    """주문 기록의 마지막 adopted 줄의 계좌 모드. 받아들이지 않았으면 None, 기록이 망가졌으면 JournalError다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    mode = None
    for record in OrderJournal(paths.folder).records():
        if record["type"] == "adopted":
            snapshot = record.get("snapshot")
            value = snapshot.get("mode") if isinstance(snapshot, dict) else None
            if not isinstance(value, str):
                raise JournalError("an adopted line has no account mode")
            mode = value
    return mode


def _broken(problem: str) -> AutoSwitch:
    return AutoSwitch(enabled=False, problem=problem)


def _shape_problem(content: object) -> str | None:
    if not isinstance(content, dict):
        return "is not a JSON object"
    if set(content) - {"enabled", "changed_at", "changed_by", "reason"}:
        return "has unknown fields"
    if not isinstance(content.get("enabled"), bool):
        return "has no true or false enabled"
    at = content.get("changed_at")
    try:
        parsed = datetime.fromisoformat(at) if isinstance(at, str) else None
    except ValueError:
        parsed = None
    if parsed is None or parsed.tzinfo is None:
        return "has no ISO changed_at with a time zone"
    if content.get("changed_by") not in CHANGED_BY:
        return "has an unknown changed_by"
    try:
        require_reason(content.get("reason"))
    except (TypeError, ValueError):
        return "has a wrong reason"
    return None
