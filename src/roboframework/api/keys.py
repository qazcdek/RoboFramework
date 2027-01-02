"""엔진 API의 키 관리 경로: 목록, 넣기·바꾸기, 지우기. 값은 어떤 응답에도 싣지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
@doc: knowledge/semantic/design/EngineApi.md#216-키-오류
"""

import contextlib
import json
import logging
import os
import fcntl
import re
import shlex
import unicodedata
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from roboframework.api import reading
from roboframework.api.settings import ApiSettings
from roboframework.secrets import SecretKeyError, SecretPaths, SecretStore, SecretStoreError
from roboframework.secrets.store import KEY_FILE_ENV, STORE_FILE_ENV
from roboframework.trading.journal import LOCK_FILE_NAME, JournalError, view_records
from roboframework.trading.member import require_email

_LOG = logging.getLogger(__name__)
_VALUE_LIMIT = 4096
# 증권사 연결(broker/kis.py)이 받는 모양과 같다. 뒤 두 자리가 없으면 01이다.
_ACCOUNT_NO = re.compile(r"([0-9]{8})-?([0-9]{2})?")
_PAPER_KEYS = frozenset({"KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET", "KIS_PAPER_ACCOUNT_NO"})
_ACCOUNT_KEY = "KIS_PAPER_ACCOUNT_NO"
_SPLIT_COMMAND = "uv run python -m roboframework.services split-secrets --to {target} {names}"


@dataclass(frozen=True, slots=True)
class KeySpec:
    """정한 키 하나의 쓰임.

    @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
    """

    group: str
    purpose: str
    mode: str | None
    use: str
    services: tuple[str, ...]


# 이름 → 쓰임. 순서가 응답의 순서다. 실전(live) 키는 시세에만 쓴다(S43).
# @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
# @doc: knowledge/semantic/design/EngineApi.md#5-패키지-구조
KEYS: dict[str, KeySpec] = {
    "KIS_APP_KEY": KeySpec(
        "broker", "한국투자증권 실전 앱 키. 시세·호가를 받는 데만 쓴다. 주문에 쓰지 않는다.",
        "live", "market_data_only", ("collection", "realtime"),
    ),
    "KIS_APP_SECRET": KeySpec(
        "broker", "한국투자증권 실전 앱 시크릿. 시세·호가를 받는 데만 쓴다. 주문에 쓰지 않는다.",
        "live", "market_data_only", ("collection", "realtime"),
    ),
    "KIS_PAPER_APP_KEY": KeySpec(
        "broker", "한국투자증권 모의투자 앱 키", "paper", "paper_orders", ("trading", "realtime"),
    ),
    "KIS_PAPER_APP_SECRET": KeySpec(
        "broker", "한국투자증권 모의투자 앱 시크릿", "paper", "paper_orders", ("trading", "realtime"),
    ),
    "KIS_PAPER_ACCOUNT_NO": KeySpec(
        "broker", "한국투자증권 모의투자 계좌번호", "paper", "paper_orders", ("trading",),
    ),
    "DATA_GO_KR_API_KEY": KeySpec("data", "공공데이터포털 API 키(일봉)", None, "data", ("collection",)),
    "DART_API_KEY": KeySpec("data", "DART 공시 API 키", None, "data", ("collection",)),
    "GEMINI_API_KEY": KeySpec(
        "llm", "Gemini 유료 키. 에이전트(M5)가 LLM을 부를 때 쓴다. 아직 이 키를 쓰는 서비스(컨테이너)는 없다.",
        None, "llm", (),
    ),
    "GEMINI_FREE_API_KEY": KeySpec(
        "llm", "Gemini 무료 등급 키. 연결 시험처럼 허락한 일만 쓴다. 보낸 내용이 구글의 제품 개선에 쓰일 수 있다.",
        None, "llm", (),
    ),
    "TELEGRAM_BOT_TOKEN": KeySpec("notify", "텔레그램 봇 토큰", None, "notify", ("telegram",)),
    "SUPABASE_PUBLISHABLE_KEY": KeySpec(
        "account", "Supabase 공개 키(회원 로그인, 투자 이력 올리기)", None, "account", ("trading",),
    ),
    "SUPABASE_EMAIL": KeySpec(
        "account", "회원 계정 이메일(세션이 풀리면 저절로 다시 로그인하는 데 쓴다)", None, "account", ("trading",),
    ),
    "SUPABASE_PASSWORD": KeySpec(
        "account", "회원 계정 비밀번호(저절로 다시 로그인하는 데 쓴다)", None, "account", ("trading",),
    ),
}

# 서비스 → (나눈 키 파일, 든 이름). 컨테이너 배치 설계 4.1.2와 같다.
# @doc: knowledge/semantic/design/EngineApi.md#5-패키지-구조
SPLIT_FILES: dict[str, tuple[str, tuple[str, ...]]] = {
    "collection": ("secrets-collection.json", ("KIS_APP_KEY", "KIS_APP_SECRET", "DATA_GO_KR_API_KEY", "DART_API_KEY")),
    "trading": (
        "secrets-trading.json",
        (
            "KIS_PAPER_APP_KEY",
            "KIS_PAPER_APP_SECRET",
            "KIS_PAPER_ACCOUNT_NO",
            "SUPABASE_PUBLISHABLE_KEY",
            "SUPABASE_EMAIL",
            "SUPABASE_PASSWORD",
        ),
    ),
    "telegram": ("secrets-telegram.json", ("TELEGRAM_BOT_TOKEN",)),
    "realtime": (
        "secrets-realtime.json",
        ("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET"),
    ),
}


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(code)
        self.status, self.code, self.message = status, code, message


class KeyRoutes:
    """키 경로를 앱에 단다. 보관소는 SecretStore를 그대로 쓴다.

    @doc: knowledge/semantic/design/EngineApi.md#5-패키지-구조
    """

    def __init__(
        self, settings: ApiSettings, clock: Callable[[], datetime], *, environ: Mapping[str, str] | None = None
    ) -> None:
        self._settings = settings
        self._clock = clock
        # 나눈 파일의 위치와 기본 보관소를 정하는 환경. 테스트가 바꾸는 자리다.
        self._environ = os.environ if environ is None else environ
        self._lock = threading.Lock()

    def attach(self, app: FastAPI) -> None:
        """2.13~2.15의 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
        """

        @app.get("/v1/keys")
        async def listing() -> dict[str, Any]:
            return await run_in_threadpool(self.listing)

        @app.put("/v1/keys/{name}")
        async def put(name: str, request: Request) -> Any:
            try:
                value = _value(await request.body())
            except _Refused as refused:
                return _refusal(refused)
            return await self._answer(self.put, name, value)

        @app.delete("/v1/keys/{name}")
        async def delete(name: str) -> Any:
            return await self._answer(self.delete, name)

    async def _answer(self, action: Callable[..., dict[str, Any]], *args: str) -> Any:
        try:
            return await run_in_threadpool(self._guarded, action, *args)
        except _Refused as refused:
            return _refusal(refused)

    def _guarded(self, action: Callable[..., dict[str, Any]], *args: str) -> dict[str, Any]:
        with self._lock:
            try:
                return action(*args)
            except SecretStoreError:
                name = self._paths().store_file.name
                raise _Refused(500, "store_broken", f"the secret store {name} cannot be read") from None
            except SecretKeyError:
                raise _Refused(
                    500, "key_file_problem", "the key file is missing, too open, or does not match the secret store"
                ) from None

    def listing(self) -> dict[str, Any]:
        """정한 이름마다 쓰임, 들어 있는지, 바꾼 때. 값을 풀지 않는다.

        @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
        """
        paths = self._paths()
        answer: dict[str, Any] = {
            "status": "ok",
            "problem": None,
            "store_exists": paths.store_file.exists(),
            "live_keys": "market_data_only",
        }
        try:
            stored = set(SecretStore(paths).names())
            nonces = _nonces(paths.store_file)
        except SecretStoreError:
            stored, nonces = None, {}
            answer.update(status="broken", problem=f"the secret store {paths.store_file.name} cannot be read")
        changes = _read_changes(_changes_file(paths))
        answer["keys"] = [
            {
                "name": name,
                "group": spec.group,
                "purpose": spec.purpose,
                "mode": spec.mode,
                "use": spec.use,
                "stored": None if stored is None else name in stored,
                "updated_at": None if stored is None else _updated_at(changes, nonces, name),
                "services": list(spec.services),
            }
            for name, spec in KEYS.items()
        ]
        return answer

    def put(self, name: str, value: str) -> dict[str, Any]:
        """넣거나 바꾼다. 매매 중이거나 받아들인 계좌의 계좌번호를 바꾸면 거부한다.

        @doc: knowledge/semantic/design/EngineApi.md#214-put-v1keysname
        """
        self._known(name)
        if name == "SUPABASE_EMAIL":
            try:
                require_email(value)
            except ValueError:
                raise _Refused(400, "bad_value", "SUPABASE_EMAIL is not an email address") from None
        if name == _ACCOUNT_KEY and not _ACCOUNT_NO.fullmatch(value):
            raise _Refused(400, "bad_value", "KIS_PAPER_ACCOUNT_NO must be 8 digits, optionally followed by a 2-digit code")
        paths = self._paths()
        store = SecretStore(paths)
        existed = name in store.names()
        # 처음 넣는 것과 같은 값으로 다시 넣는 것은 바꾸는 것이 아니다.
        if existed and name in _PAPER_KEYS and not _same(name, store.get(name), value):
            self._check_trading(name, deleting=False)
        store.set(name, value)
        at = self._clock()
        try:
            _record_change(paths, name, at)
            updated_at: str | None = at.isoformat()
        except (OSError, SecretStoreError):
            # 보관소에는 썼다. 바꾼 때만 모른다.
            _LOG.warning("key %s stored, but the change record cannot be written", name)
            updated_at = None
        _LOG.info("key %s %s through the engine api", name, "changed" if existed else "stored")
        return {
            "status": "ok",
            "name": name,
            "created": not existed,
            "stored": True,
            "updated_at": updated_at,
            "reaches": self._reaches(name, paths),
        }

    def delete(self, name: str) -> dict[str, Any]:
        """지운다. 매매 중이거나 받아들인 계좌의 모의 키·계좌번호는 거부한다.

        @doc: knowledge/semantic/design/EngineApi.md#215-delete-v1keysname
        """
        self._known(name)
        paths = self._paths()
        store = SecretStore(paths)
        if name in _PAPER_KEYS and name in store.names():
            self._check_trading(name, deleting=True)
        existed = store.delete(name)
        try:
            _forget_change(paths, name)
        except OSError:
            # 남은 기록은 논스가 맞지 않아 쓰이지 않는다.
            _LOG.warning("key %s deleted, but the change record cannot be written", name)
        if existed:
            _LOG.info("key %s deleted through the engine api", name)
        return {"status": "ok", "name": name, "existed": existed, "stored": False, "reaches": self._reaches(name, paths)}

    def _check_trading(self, name: str, *, deleting: bool) -> None:
        try:
            records = reading.read_journal(self._settings.trading_dir)
            view = view_records(records)
        except (reading.BrokenData, JournalError):
            raise _Refused(500, "journal_broken", "the order journal cannot be read, so nothing was changed") from None
        if view.unfinished:
            if _run_in_progress(self._settings.trading_dir):
                raise _Refused(409, "trading_running", "a trading run is not finished; change paper keys after it ends")
            raise _Refused(
                409,
                "trading_interrupted",
                f"the run {', '.join(view.unfinished)} was cut off and nobody is running it; check the account "
                "at the broker, then run `python -m roboframework.trading adopt` to clear it, then change the key; "
                "if adopt cannot reach the broker because the old key expired, first change the key with "
                "`python -m roboframework.secrets set KIS_PAPER_APP_KEY` (and KIS_PAPER_APP_SECRET), then adopt",
            )
        if not view.adopted:
            return
        if name == _ACCOUNT_KEY:
            raise _Refused(
                409,
                "account_in_use",
                "this account folder has adopted an account; use a new account folder for another account",
            )
        if deleting:
            raise _Refused(
                409, "account_in_use", "this account folder trades with this key; replace it instead of deleting it"
            )

    def _reaches(self, name: str, paths: SecretPaths) -> list[dict[str, str]]:
        environ = self._environ
        defaults = SecretPaths.from_env({k: v for k, v in environ.items() if k not in (KEY_FILE_ENV, STORE_FILE_ENV)})
        prefix = ""
        if paths != defaults:
            # 기본 보관소를 읽으면 split-secrets가 서비스의 키를 지우므로 이 보관소를 가리킨다.
            prefix = (
                f"{STORE_FILE_ENV}={shlex.quote(str(paths.store_file))} "
                f"{KEY_FILE_ENV}={shlex.quote(str(paths.key_file))} "
            )
        reaches = []
        for service in KEYS[name].services:
            file, names = SPLIT_FILES[service]
            override = environ.get(f"ROBOFRAMEWORK_{service.upper()}_SECRETS_FILE", "").strip()
            target = Path(override) if override and Path(override).is_absolute() else defaults.store_file.parent / file
            reaches.append(
                {
                    "service": service,
                    "key_file": file,
                    "when": "after_split_and_restart",
                    "command": prefix + _SPLIT_COMMAND.format(target=shlex.quote(str(target)), names=" ".join(names)),
                }
            )
        return reaches

    def _known(self, name: str) -> None:
        if name not in KEYS:
            raise _Refused(404, "unknown_key", "not one of the keys the engine api manages")

    def _paths(self) -> SecretPaths:
        return self._settings.secret_paths or SecretPaths.from_env(os.environ)


def _refusal(refused: _Refused) -> JSONResponse:
    return JSONResponse(
        status_code=refused.status, content={"error": {"code": refused.code, "message": refused.message}}
    )


def _value(body: bytes) -> str:
    try:
        content = json.loads(body) if body.strip() else None
    except (ValueError, RecursionError):
        # JSON이 아님, UTF-8이 아님, 너무 깊음, 정수 자릿수 한도를 넘는 숫자.
        raise _Refused(400, "bad_value", "body must be JSON") from None
    value = content.get("value") if isinstance(content, dict) else None
    if not isinstance(value, str) or not value or len(value) > _VALUE_LIMIT:
        raise _Refused(400, "bad_value", f"value must be text of 1 to {_VALUE_LIMIT} characters")
    if value != value.strip() or any(c in value for c in "\r\n"):
        raise _Refused(400, "bad_value", "value must not have surrounding spaces or line breaks")
    if any(unicodedata.category(c) == "Cc" for c in value):
        raise _Refused(400, "bad_value", "value must not have control characters")
    if any(unicodedata.category(c) == "Cs" for c in value):
        raise _Refused(400, "bad_value", "value must not have unpaired surrogates")
    return value


def _run_in_progress(folder: Path) -> bool:
    """주문 기록의 잠금을 누가 잡고 있는지. 잠금 파일을 만들지 않는다.

    끝나지 않은 회차가 있을 때만 부른다. 그때 새로 시작하는 회차는 어차피 INTERRUPTED로 멈추므로,
    잠깐 잡는 공유 잠금이 회차를 LOCKED로 만들어도 주문이 달라지지 않는다.
    """
    try:
        descriptor = os.open(folder / LOCK_FILE_NAME, os.O_RDONLY)
    except FileNotFoundError:
        return False
    except OSError:
        return True  # 모르면 도는 중으로 본다(기다리라는 쪽이 안전하다)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return True
    finally:
        os.close(descriptor)
    return False


def _same(name: str, old: str | None, new: str) -> bool:
    if old is None or name != _ACCOUNT_KEY:
        return old == new
    before, after = _ACCOUNT_NO.fullmatch(old), _ACCOUNT_NO.fullmatch(new)
    if before is None or after is None:
        return old == new
    return (before.group(1), before.group(2) or "01") == (after.group(1), after.group(2) or "01")


def _changes_file(paths: SecretPaths) -> Path:
    return paths.store_file.with_name(paths.store_file.name + ".changes.json")


def _nonces(store_file: Path) -> dict[str, str]:
    """보관소 항목마다의 논스(비밀이 아니다). 바꾼 때의 기록이 아직 맞는지 보는 데 쓴다."""
    try:
        document = json.loads(store_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        raise SecretStoreError("unreadable") from None
    entries = document.get("entries") if isinstance(document, dict) else None
    if not isinstance(entries, dict):
        raise SecretStoreError("shape")
    return {name: entry.get("nonce") for name, entry in entries.items() if isinstance(entry, dict)}


def _read_changes(path: Path) -> dict[str, dict[str, str]]:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return content if isinstance(content, dict) else {}


def _updated_at(changes: dict[str, Any], nonces: dict[str, str], name: str) -> str | None:
    record = changes.get(name)
    if not isinstance(record, dict) or name not in nonces or record.get("nonce") != nonces[name]:
        # 명령줄로 바꿨으면 논스가 달라 모른다.
        return None
    at = record.get("at")
    return at if isinstance(at, str) else None


def _record_change(paths: SecretPaths, name: str, at: datetime) -> None:
    path = _changes_file(paths)
    changes = _read_changes(path)
    changes[name] = {"at": at.isoformat(), "nonce": _nonces(paths.store_file).get(name)}
    _write_private(path, changes)


def _forget_change(paths: SecretPaths, name: str) -> None:
    path = _changes_file(paths)
    changes = _read_changes(path)
    if changes.pop(name, None) is not None:
        _write_private(path, changes)


def _write_private(path: Path, content: dict[str, Any]) -> None:
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(content, stream, indent=2, sort_keys=True)
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
