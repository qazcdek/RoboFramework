"""실전 계좌의 파일을 읽어 화면에 보일 상태를 만든다.

@doc: knowledge/semantic/design/EngineApi.md
"""

import hmac
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.api import reading
from roboframework.api.settings import LIVE_PATHS, ApiSettings
from roboframework.broker import AccountMode
from roboframework.risk import RiskSettingsError, load_settings
from roboframework.risk.emergency import halt_state
from roboframework.risk.limits import DEFAULT_HALT_FILE_NAME
from roboframework.services.telegram_folder import AnswerFileError, TelegramFolder
from roboframework.services.trading import TradingDays, TradingDayState
from roboframework.services.trading_live import clean_line
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import other_account
from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.live_permit import PERMIT_FILE_NAME, read_account, read_permit
from roboframework.trading.live_stop import LiveStop

_SEOUL = ZoneInfo("Asia/Seoul")
_LIVE = AccountMode.LIVE
_WRONG_FOLDER = "the folder is not the live account's"
_PATH_TEXT = re.compile(r'(?<![\w])(?:[A-Za-z]:[\\/]|/)[^\s"<>]+')
_REQUEST_NAME = re.compile(r"live-trade-\d{4}-\d{2}-\d{2}-[0-9a-f]+")


class LiveAccountView:
    """실전의 계좌 폴더와 정지 파일, 장부와 오늘의 상태를 확인한다.

    @doc: knowledge/semantic/design/EngineApi.md
    """

    def __init__(self, settings: ApiSettings) -> None:
        self.settings = settings

    def listing(self) -> dict[str, Any]:
        settings = self.settings
        missing = [
            name for key, name in LIVE_PATHS.items()
            if not _usable(getattr(settings, key), folder=key != "live_risk_settings")
        ]
        if self.paths()[0] is None and LIVE_PATHS["live_trading_dir"] not in missing:
            missing.append(LIVE_PATHS["live_trading_dir"])
        if self.halt_shared() and LIVE_PATHS["live_halt_dir"] not in missing:
            missing.append(LIVE_PATHS["live_halt_dir"])
        live = "not_given" if not settings.has_live_settings else "partial" if missing else "ready"
        paper = _usable(settings.trading_dir)
        return {"accounts": [
            {"account": "paper", "setup": "ready" if paper else "partial",
             "missing": [] if paper else ["ROBOFRAMEWORK_TRADING_DIR"]},
            {"account": "live", "setup": live, "missing": [] if live == "not_given" else missing},
        ]}

    def paths(self) -> tuple[AccountPaths | None, str | None]:
        folder = self.settings.live_trading_dir
        variable = LIVE_PATHS["live_trading_dir"]
        if folder is None:
            return None, f"{variable} is not set"
        if not _usable(folder):
            return None, f"{variable} is not a readable absolute directory"
        try:
            assert folder is not None
            root = folder.resolve(strict=True)
            paper = self.settings.trading_dir.resolve()
            if root.is_relative_to(paper) or paper.is_relative_to(root):
                return None, _WRONG_FOLDER
            paths = AccountPaths(root)
            if read_account(paths.account_file) is not None:
                return paths, None
        except (OSError, RuntimeError, LivePermitError):
            pass
        return None, _WRONG_FOLDER

    def journal(self) -> tuple[list[dict[str, Any]] | None, str | None]:
        paths, problem = self.paths()
        if paths is None:
            return None, problem
        try:
            records = reading.read_journal(paths.folder)
        except (reading.BrokenData, RecursionError):
            return None, "the live order journal cannot be read"
        if other_account(records, _LIVE) is not None:
            return None, _WRONG_FOLDER
        return records if any(row["type"] == "adopted" for row in records) else [], None

    def switch_paths(self) -> tuple[AccountPaths | None, str | None]:
        paths, problem = self.paths()
        if paths is not None and self.journal()[1] == _WRONG_FOLDER:
            return None, _WRONG_FOLDER
        return paths, problem

    def halt_path(self) -> Path | None:
        folder = self.settings.live_halt_dir
        return folder / DEFAULT_HALT_FILE_NAME if folder is not None and _usable(folder) else None

    def halt_shared(self) -> bool:
        place = self.halt_path()
        risk = self.settings.risk_settings
        if place is None or risk is None:
            return False
        try:
            paper = load_settings(risk).halt_file
            if place.resolve() == paper.resolve():
                return True
            return place.samefile(paper)
        except (RiskSettingsError, OSError, RuntimeError):
            return False

    def targets(self, names: dict[str, str]) -> dict[str, Any]:
        records, problem = self.journal()
        if problem is not None:
            return {**reading.empty_targets(), "status": "broken", "problem": problem}
        if not records:
            return reading.empty_targets()
        paths, problem = self.paths()
        if paths is None:
            return {**reading.empty_targets(), "status": "broken", "problem": problem}
        return reading.targets_latest(paths.service_targets_dir, names, account=_LIVE)

    def safety(self, now: datetime) -> dict[str, Any]:
        records, journal_problem = self.journal()
        halt_at = self.halt_path()
        halted = None if halt_at is None else halt_state(halt_at)
        risk_path = self.settings.live_risk_settings
        limits = None
        if risk_path is not None and risk_path.is_absolute():
            try:
                risk = load_settings(risk_path, _LIVE)
                if risk.limits.max_account_value is not None:
                    limits = reading._limits(risk.limits) | {"max_account_value": reading.plain(risk.limits.max_account_value)}
            except RiskSettingsError:
                pass
        problem = journal_problem
        if halted is None:
            problem = "ROBOFRAMEWORK_LIVE_HALT_DIR is not a readable absolute directory"
        elif self.halt_shared():
            problem = "the live halt file is shared with the paper account"
        elif limits is None:
            problem = "ROBOFRAMEWORK_LIVE_RISK_SETTINGS has no usable live limits"
        day = now.astimezone(_SEOUL).date()
        note = reading.halt_info(halt_at) if halted and halt_at is not None else None
        if note is not None:
            note = {"halted_at": _stamp(note.get("halted_at")), "reason": _safe(note.get("reason") or note.get("note"))}
        return {"status": "broken" if problem else "ok", "as_of": now.isoformat(), "problem": problem,
                "halted": halted, "halt": note, "settings_ok": limits is not None, "today": day.isoformat(),
                "limits": limits, "used": None if records is None else reading._used(records, day)}

    def today(self, now: datetime) -> dict[str, Any]:
        day = now.astimezone(_SEOUL).date()
        paths, problem = self.paths()
        if paths is not None and self.journal()[1] == _WRONG_FOLDER:
            paths, problem = None, _WRONG_FOLDER
        question = {"state": None, "asked_at": None, "expires_at": None}
        order = {"state": None, "detail": None}
        lock = {"state": None, "since": None, "cause": None, "message": None}
        status = "broken"
        if paths is not None:
            lock = _lock(paths)
            days = TradingDays(paths.folder, _LIVE.value)
            try:
                state = TradingDayState.from_json(days.path(day).read_text(encoding="utf-8"))
                if state.account != _LIVE.value:
                    raise ValueError("wrong account")
            except FileNotFoundError:
                state = None
            except (OSError, ValueError, KeyError, TypeError, RecursionError):
                problem = "today's live service record cannot be read"
                state = None
            if problem is None:
                if state is not None and state.day != day:
                    state = None
                status = "empty" if state is None else "ok"
                question = self._question(state, now)
                result = (state.order or {}) if state is not None else {}
                outcome = result.get("status")
                order = {"state": outcome if outcome in ("started", "done", "skipped") else "not_yet",
                         "detail": _safe(result.get("detail")) if outcome == "skipped" else None}
        return {"status": status, "as_of": now.isoformat(), "problem": problem, "day": day.isoformat(),
                "question": question, "order": order, "lock": lock, "permit": self._permit(paths, now)}

    def _question(self, state: TradingDayState | None, now: datetime) -> dict[str, Any]:
        folder = self.settings.live_telegram_dir
        result: dict[str, Any] = {"state": None, "asked_at": None, "expires_at": None}
        if folder is None or not _usable(folder):
            return result
        if state is None:
            return {**result, "state": "not_asked"}
        if state.approval_needed is False:
            return {**result, "state": "not_needed"}
        asked = state.asked_id
        if asked is None:
            return {**result, "state": "not_asked"}
        if not _REQUEST_NAME.fullmatch(asked) or not asked.startswith(f"live-trade-{state.day}-"):
            return result
        confirmation = state.confirmation or {}
        sent, expires = _stamp(confirmation.get("sent_at")), _stamp(confirmation.get("expires_at"))
        if sent is None or expires is None:
            return result
        result.update(asked_at=sent, expires_at=expires)
        try:
            answer = TelegramFolder(folder).read_answer_checked(asked)
        except (AnswerFileError, OSError, ValueError, RecursionError):
            return result
        end = datetime.fromisoformat(expires)
        if state.approval in ("approved", "rejected", "expired"):
            choice = state.approval
        elif answer is not None:
            choice = "expired" if answer.expired or answer.answered_at >= end else answer.decision
        else:
            choice = "expired" if now >= end else "waiting"
        return {**result, "state": choice}

    def _permit(self, paths: AccountPaths | None, now: datetime) -> dict[str, Any]:
        empty = dict.fromkeys(("state", "level", "from", "until", "max_account_value"))
        folder = self.settings.live_permit_dir
        if folder is None or not _usable(folder):
            return empty
        try:
            try:
                (folder / PERMIT_FILE_NAME).lstat()
            except FileNotFoundError:
                return {**empty, "state": "none"}
            found = read_permit(folder, now=now)
            check = read_account(paths.account_file) if paths is not None else None
        except (LivePermitError, OSError):
            return empty
        if paths is not None and (check is None or not hmac.compare_digest(check, found.account_check)):
            return empty
        permit, day = found.permit, now.astimezone(_SEOUL).date()
        status = "not_yet" if day < permit.first else "expired" if day > permit.until else "valid"
        return {"state": status, "level": permit.level.value, "from": permit.first.isoformat(),
                "until": permit.until.isoformat(), "max_account_value": reading.plain(permit.max_account_value)}


def _usable(path: Path | None, *, folder: bool = True) -> bool:
    if path is None or not path.is_absolute():
        return False
    try:
        return path.is_dir() if folder else path.is_file()
    except OSError:
        return False


def _safe(text: object) -> str | None:
    return clean_line(_PATH_TEXT.sub("[path]", text)) if isinstance(text, str) and text else None


def _stamp(text: object) -> str | None:
    if isinstance(text, str):
        try:
            found = datetime.fromisoformat(text)
            return found.isoformat() if found.utcoffset() is not None else None
        except ValueError:
            pass
    return None


def _lock(paths: AccountPaths) -> dict[str, Any]:
    try:
        found = LiveStop(paths).read()
        if found is None:
            return {"state": "open", "since": None, "cause": None, "message": None}
        stamp = _stamp(found["at"])
        if stamp is not None:
            return {"state": "running" if found["status"] == "running" else "locked", "since": stamp,
                    "cause": _safe(found["status"]), "message": _safe(found["message"])}
    except LivePermitError:
        pass
    return {"state": "locked", "since": None, "cause": "unreadable", "message": None}
