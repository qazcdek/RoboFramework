"""Docker 정리 경로(2.21~2.25). 설정·기록 파일은 정리 도구의 함수로 읽고 쓰고, docker와 systemctl이 드는 일은
`python -m roboframework.services docker-cleanup <action> --json`을 새 프로세스로 부른다.

@doc: knowledge/semantic/design/EngineApi.md#221-get-v1docker-cleanup
"""

import asyncio
import contextlib
import json
import logging
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from roboframework.services.docker_cleanup import (
    TIMER_UNIT,
    CleanupLog,
    CleanupPaths,
    CleanupSettings,
    load_settings,
    save_settings,
)

_LOG = logging.getLogger(__name__)
_CHILD_ENV = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "TMPDIR", "PYTHONPATH", "VIRTUAL_ENV",
    "XDG_CONFIG_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
    "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT",
    "ROBOFRAMEWORK_DOCKER_CLEANUP_SETTINGS", "ROBOFRAMEWORK_DOCKER_CLEANUP_LOG",
)  # fmt: skip
_TOP_KEYS = frozenset({"enabled", "schedule", "weekday", "time", "build_cache"})
_CACHE_KEYS = frozenset({"enabled", "older_than_days"})
_OUTPUT_LIMIT = 4 * 1024 * 1024


class _Refused(Exception):
    def __init__(self, status: int, code: str, message: str, state: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.status, self.code, self.message, self.state = status, code, message, state


class DockerCleanupRoutes:
    """Docker 정리 경로를 앱에 단다. command는 도구 명령의 앞부분이고 environ은 경로와 자식 환경이다(테스트가 바꾼다).

    @doc: knowledge/semantic/design/EngineApi.md#221-get-v1docker-cleanup
    """

    def __init__(
        self,
        clock: Callable[[], datetime],
        *,
        command: Sequence[str] | None = None,
        environ: Mapping[str, str] | None = None,
        timeout: float = 120.0,
        run_timeout: float = 1800.0,
    ) -> None:
        self._clock = clock
        self._command = tuple(command or (sys.executable, "-m", "roboframework.services", "docker-cleanup"))
        self._environ = os.environ if environ is None else environ
        self._timeout = timeout
        self._run_timeout = run_timeout
        self._busy: str | None = None
        self._run_started_at: datetime | None = None
        self._last_request: dict[str, Any] | None = None
        self._task: asyncio.Task[None] | None = None

    def attach(self, app: FastAPI) -> None:
        """2.21~2.24의 경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#221-get-v1docker-cleanup
        """

        @app.get("/v1/docker-cleanup")
        async def status() -> Any:
            return await run_in_threadpool(self.status)

        @app.get("/v1/docker-cleanup/preview")
        async def preview() -> Any:
            try:
                self._settings_or_refuse()
                code, body = await self._tool("preview", self._timeout)
                if code == 0 and "error" not in body:
                    return body
                if code == 2:
                    raise _Refused(409, "cleanup_settings_broken", str(body.get("error", "")))
                raise _Refused(503, "docker_unavailable", str(body.get("error", "docker cannot be used")))
            except _Refused as refused:
                return _refusal(refused)

        @app.put("/v1/docker-cleanup/settings")
        async def change(request: Request) -> Any:
            try:
                changes = _body(await request.body())
                self._claim("settings")
                try:
                    return await self._change(changes)
                finally:
                    self._busy = None
            except _Refused as refused:
                return _refusal(refused)

        @app.post("/v1/docker-cleanup/run")
        async def run() -> Any:
            try:
                settings = self._settings_or_refuse()
                if not settings.enabled:
                    raise _Refused(
                        409, "cleanup_disabled", "cleanup is off; the tool removes nothing until it is turned on"
                    )
                self._claim("run")
            except _Refused as refused:
                return _refusal(refused)
            started = self._clock()
            self._run_started_at = started
            self._last_request = None
            self._task = asyncio.create_task(self._run_in_background(started))
            return JSONResponse(status_code=202, content={"started": True, "started_at": started.isoformat()})

    def status(self) -> dict[str, Any]:
        """설정, 예약, 마지막 기록과 이 API가 시작한 정리. docker와 systemctl을 부르지 않는다.

        @doc: knowledge/semantic/design/EngineApi.md#221-get-v1docker-cleanup
        """
        paths = self._paths()
        try:
            settings: dict[str, Any] | None = load_settings(paths).to_mapping()
            problem = None
        except ValueError as error:
            settings, problem = None, str(error)
        try:
            last = CleanupLog(paths.log_file).last()
        except (OSError, UnicodeDecodeError) as error:
            last = {"status": "unreadable", "error": type(error).__name__}
        return {
            "settings": settings,
            "settings_error": problem,
            "schedule": {
                "kind": "systemd-user",
                "installed": paths.service_file.exists() and paths.timer_file.exists(),
                "unit": TIMER_UNIT,
            },
            "last": last,
            "running": self._busy == "run",
            "run_started_at": None if self._run_started_at is None or self._busy != "run"
            else self._run_started_at.isoformat(),
            "last_request": self._last_request,
            "settings_file": str(paths.settings_file),
            "log_file": str(paths.log_file),
        }

    def _paths(self) -> CleanupPaths:
        return CleanupPaths.from_env(self._environ)

    def _settings_or_refuse(self) -> CleanupSettings:
        try:
            return load_settings(self._paths())
        except ValueError as error:
            raise _Refused(409, "cleanup_settings_broken", f"the cleanup settings are broken: {error}") from None

    def _claim(self, action: str) -> None:
        # 한 번에 하나만 돈다. 이벤트 루프 안에서만 바꾸므로 따로 잠그지 않는다.
        if self._busy is not None:
            since = "" if self._run_started_at is None or self._busy != "run" else f" since {self._run_started_at.isoformat()}"
            raise _Refused(409, "cleanup_busy", f"a cleanup {self._busy} is already in progress{since}")
        self._busy = action

    async def _change(self, changes: dict[str, Any]) -> dict[str, Any]:
        paths = self._paths()
        try:
            current: dict[str, Any] | None = load_settings(paths).to_mapping()
        except ValueError as error:
            if changes == {"enabled": False}:
                # 깨진 파일은 고쳐 쓰지 않고 예약만 지운다(도구의 disable).
                await self._schedule("disable")
                return await run_in_threadpool(self.status)
            if not _complete(changes):
                raise _Refused(
                    409,
                    "cleanup_settings_broken",
                    f"the cleanup settings are broken ({error}); send all keys to replace them, or turn cleanup off",
                ) from None
            current = None
        merged = _merge(current or {}, changes)
        try:
            wanted = CleanupSettings.from_mapping(merged)
        except ValueError as error:
            raise _Refused(400, "bad_request", str(error)) from None
        turn_on = wanted.enabled
        was_on = current is not None and current.get("enabled") is True
        off = CleanupSettings.from_mapping({**wanted.to_mapping(), "enabled": False})
        try:
            await run_in_threadpool(save_settings, paths, off)
        except OSError as error:
            raise _Refused(500, "cleanup_settings_unwritable", f"cannot write the settings file: {type(error).__name__}") from None
        try:
            await self._schedule("enable" if turn_on else "disable")
        except _Refused as refused:
            if turn_on:
                raise await self._after_failed_enable(refused, was_on, current) from None
            raise self._with_state(refused, "turned_off" if was_on else "stayed_off") from None
        return await run_in_threadpool(self.status)

    async def _after_failed_enable(
        self, refused: _Refused, was_on: bool, previous: dict[str, Any] | None
    ) -> _Refused:
        """켜기가 어떤 까닭으로든 실패한 뒤의 뒷정리. 켜져 있던 것이면 앞 설정으로 한 번 되돌려 본다."""
        paths = self._paths()
        if was_on and previous is not None:
            try:
                old = CleanupSettings.from_mapping({**previous, "enabled": False})
                await run_in_threadpool(save_settings, paths, old)
                await self._schedule("enable")
                return self._with_state(refused, "restored")
            except (_Refused, OSError, ValueError):
                pass
        try:
            await self._schedule("disable")  # 남은 단위 파일을 치운다
        except _Refused:
            pass
        return self._with_state(refused, "turned_off" if was_on else "stayed_off")

    def _with_state(self, refused: _Refused, outcome: str) -> _Refused:
        paths = self._paths()
        try:
            enabled: bool | None = load_settings(paths).enabled
        except ValueError:
            enabled = None
        installed = paths.service_file.exists() or paths.timer_file.exists()
        # 뒷정리 뒤에 다시 읽은 설정에 맞춘다(도구가 설정까지 켜 놓고 죽었을 수 있다).
        if enabled is True and outcome != "restored":
            outcome = "left_on"
        elif enabled is not True and outcome == "restored":
            outcome = "turned_off"
        elif enabled is None:
            outcome = "unknown"
        words = {
            "restored": "the previous settings and schedule were put back; cleanup is still on",
            "turned_off": "cleanup that was on is now off",
            "stayed_off": "cleanup stays off",
            "left_on": "cleanup is on (the tool turned it on before it failed, and turning it off failed too)",
            "unknown": "the cleanup settings cannot be read, so whether cleanup is on is unknown",
        }[outcome]
        if enabled is False and installed:
            words += "; the schedule unit files are left behind (turn cleanup off again to remove them)"
        state = {"outcome": outcome, "enabled": enabled, "schedule_installed": installed}
        return _Refused(refused.status, refused.code, f"{words}: {refused.message}", state)

    async def _schedule(self, action: str) -> None:
        code, body = await self._tool(action, self._timeout)
        if code == 0 and "error" not in body:
            return
        message = str(body.get("error", f"docker-cleanup {action} failed"))
        if code == 2:
            raise _Refused(500, "cleanup_settings_unwritable", message)
        raise _Refused(502, "schedule_failed", message)

    async def _run_in_background(self, started: datetime) -> None:
        try:
            code, body = await self._tool("run", self._run_timeout)
            if code == 2 or "status" not in body:
                self._last_request = {
                    "action": "run", "at": started.isoformat(), "error": str(body.get("error", f"exit code {code}"))}  # fmt: skip
        except _Refused as refused:
            self._last_request = {"action": "run", "at": started.isoformat(), "error": refused.message}
        except Exception as error:  # 정리가 이 API를 멈추게 하지 않는다
            _LOG.error("docker cleanup run failed: %s", type(error).__name__)
            self._last_request = {"action": "run", "at": started.isoformat(), "error": type(error).__name__}
        finally:
            self._busy = None

    async def _tool(self, action: str, timeout: float) -> tuple[int, dict[str, Any]]:
        try:
            process = await asyncio.create_subprocess_exec(
                *self._command, action, "--json",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=_OUTPUT_LIMIT,
                env=self._child_environment(),
            )
        except OSError as error:
            raise _Refused(500, "cleanup_failed", f"cannot start docker-cleanup: {type(error).__name__}") from None
        try:
            out, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                process.kill()
            await process.wait()
            raise _Refused(504, "cleanup_timeout", f"docker-cleanup {action} took more than {timeout:g} seconds") from None
        try:
            body = json.loads(out.decode("utf-8").strip().splitlines()[-1])
        except (UnicodeDecodeError, IndexError, ValueError):
            raise _Refused(
                500, "cleanup_failed", f"docker-cleanup {action} ended with exit code {process.returncode} and no answer"
            ) from None
        if not isinstance(body, dict):
            raise _Refused(500, "cleanup_failed", f"docker-cleanup {action} answered in a wrong shape")
        return int(process.returncode or 0), body

    def _child_environment(self) -> dict[str, str]:
        return {name: self._environ[name] for name in _CHILD_ENV if name in self._environ}


def _body(body: bytes) -> dict[str, Any]:
    try:
        content = json.loads(body) if body.strip() else None
    except (ValueError, RecursionError):
        raise _Refused(400, "bad_request", "body must be JSON") from None
    if not isinstance(content, dict):
        raise _Refused(400, "bad_request", "body must be a JSON object")
    unknown = sorted(set(content) - _TOP_KEYS)
    if unknown:
        raise _Refused(400, "bad_request", f"unknown settings key: {', '.join(unknown)}")
    cache = content.get("build_cache")
    if "build_cache" in content:
        if not isinstance(cache, dict):
            raise _Refused(400, "bad_request", "build_cache must be a JSON object")
        unknown = sorted(set(cache) - _CACHE_KEYS)
        if unknown:
            raise _Refused(400, "bad_request", f"unknown settings key: build_cache.{', build_cache.'.join(unknown)}")
    return content


def _complete(changes: Mapping[str, Any]) -> bool:
    cache = changes.get("build_cache")
    return set(changes) == _TOP_KEYS and isinstance(cache, dict) and set(cache) == _CACHE_KEYS


def _merge(current: Mapping[str, Any], changes: Mapping[str, Any]) -> dict[str, Any]:
    merged = dict(current)
    for key, value in changes.items():
        if key == "build_cache":
            merged["build_cache"] = {**dict(current.get("build_cache") or {}), **value}
        else:
            merged[key] = value
    return merged


def _refusal(refused: _Refused) -> JSONResponse:
    error: dict[str, Any] = {"code": refused.code, "message": refused.message}
    if refused.state is not None:
        error["state"] = refused.state
    return JSONResponse(status_code=refused.status, content={"error": error})
