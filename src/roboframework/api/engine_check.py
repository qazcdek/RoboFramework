"""정지가 매매에 닿는지 묻는 경로(2.30, 읽기만). 견주는 일은 `engine-api check`를 자식으로 불러 맡기고, 이 API가 정말
쓰는 경로와 맞는지만 더 본다.

@doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
"""

import asyncio
import contextlib
import json
import logging
import os
import re
import signal
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI

from roboframework.api.settings import ApiSettings

_LOG = logging.getLogger(__name__)
# 자식에 넘기는 전부다. `ROBOFRAMEWORK_*`를 넘기면 이 API의 옛 값이 `.env`의 빈칸을 메워 같다고 나올 수 있다.
_CHILD_ENV = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    "DOCKER_HOST", "DOCKER_CONFIG", "DOCKER_CONTEXT",
)  # fmt: skip
_PATHS = ("trading_dir", "risk_settings", "targets_dir", "data_dir")
_REACHES = ("yes", "no", "unknown")
_ANSWERED = (0, 4, 5)  # 견준 결과가 있는 종료 코드
_BAD_SETTINGS = 2
_NAME = re.compile(r"ROBOFRAMEWORK_[A-Z0-9_]+")
# 응답에 실어도 되는 글이 말하는 변수. 다른 변수의 글에는 `.env`의 다른 값이 들어 있을 수 있다.
_SHOWN_NAMES = frozenset({
    "ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_TARGETS_DIR", "ROBOFRAMEWORK_DATA_DIR", "ROBOFRAMEWORK_RISK_DIR",
    "ROBOFRAMEWORK_RISK_SETTINGS", "ROBOFRAMEWORK_RISK_SETTINGS_NAME",
})  # fmt: skip
# check가 그 밖에 경로로 읽는 변수. 2로 끝난 까닭이 이것이면 이름만 알린다.
_PATH_NAMES = _SHOWN_NAMES | {
    "ROBOFRAMEWORK_SECRETS_FILE", "ROBOFRAMEWORK_SECRETS_KEY_FILE", "ROBOFRAMEWORK_SUPABASE_SESSION",
}  # fmt: skip
_BAD_PATH = re.compile(r"(ROBOFRAMEWORK_[A-Z0-9_]+) must be an absolute path, got ")


class EngineCheckRoutes:
    """2.30의 경로를 앱에 단다. command와 environ은 테스트가 바꾸는 자식의 명령과 환경이다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """

    def __init__(
        self,
        settings: ApiSettings,
        clock: Callable[[], datetime],
        *,
        command: Sequence[str] | None = None,
        environ: Mapping[str, str] | None = None,
        timeout: float = 60.0,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._command = tuple(command or (sys.executable, "-m", "roboframework.services", "engine-api"))
        self._environ = os.environ if environ is None else environ
        self._timeout = timeout
        self._task: asyncio.Task[dict[str, Any]] | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._closing = False

    def attach(self, app: FastAPI) -> None:
        """경로를 단다.

        @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
        """

        @app.get("/v1/engine-check")
        async def engine_check() -> dict[str, Any]:
            if self._task is None or self._task.done():
                self._task = asyncio.create_task(self._check())
            # 묻던 쪽 하나가 끊겨도 함께 기다리는 다른 쪽의 확인은 이어진다.
            return await asyncio.shield(self._task)

    def stop(self) -> None:
        """도는 자식을 바로 끝내고 새 자식을 띄우지 않는다. 신호 처리기에서 불러도 된다.

        @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
        """
        self._closing = True
        if self._process is not None:
            _kill(self._process)

    async def _check(self) -> dict[str, Any]:
        answer: dict[str, Any] = {
            "status": "unknown", "reason": "check_failed", "checked_at": self._clock().isoformat(), "container": None,
            "settings": None, "findings": [], "problems": [], "warnings": [],
        }  # fmt: skip
        has_live = self._settings.has_live_settings
        if has_live:
            answer["accounts"] = {
                account: {action: {"status": "unknown", "code": None} for action in ("halt", "auto_trading")}
                for account in ("paper", "live")
            }
        env_file = self._settings.engine_env_file
        if env_file is None or not env_file.is_absolute():
            return {**answer, "reason": "not_started_by_run"}
        try:
            code, out = await self._run(env_file)
        except TimeoutError:
            return {**answer, "reason": "timeout"}
        except OSError as error:
            _LOG.warning("engine-api check cannot start: %s", type(error).__name__)
            return answer
        body = _read(out)
        if body is None:
            _LOG.warning("engine-api check ended with exit code %s and no usable answer", code)
            return answer
        answer.update({name: [text for text in body[name] if _is_shown(text)] for name in ("problems", "warnings")})
        if code == _BAD_SETTINGS:
            answer["problems"].extend(_names_to_fix(body["problems"]))
        if code not in _ANSWERED or body["settings"] is None:
            return answer
        answer.update({name: body[name] for name in ("container", "settings", "findings")})
        differing = await asyncio.to_thread(self._differing, body["settings"])
        if has_live:
            checks = body.get("accounts")
            if not _valid_accounts(checks):
                return answer
            answer["accounts"] = checks
            if body.get("live_signature") != self._settings.live_path_signature:
                answer["accounts"] = {**checks, "live": {
                    action: {"status": "different", "code": "live_stale_settings"} for action in ("halt", "auto_trading")
                }}
                answer["problems"].append("떠 있는 엔진 API의 실전 설정이 환경 변수 파일과 다릅니다. 엔진 API를 다시 띄우세요.")
                answer["findings"] = [*answer["findings"], {"code": "live_stale_settings", "reach": "no"}]
                return {**answer, "status": "different", "reason": "live_stale_settings"}
            if differing:
                answer["accounts"] = {**checks, "paper": {
                    action: {"status": "different", "code": "stale_settings"} for action in ("halt", "auto_trading")
                }}
        return _judge(answer, code, body, differing)

    def _differing(self, read: Mapping[str, str | None]) -> list[str]:
        """이 API가 쓰는 경로와 check가 지금의 `.env`에서 읽은 경로가 다른 칸."""
        return [name for name in _PATHS if _real(getattr(self._settings, name)) != _real(read[name])]

    async def _run(self, env_file: Path) -> tuple[int, bytes]:
        if self._closing:
            raise ProcessLookupError("the engine api is shutting down")
        process = await asyncio.create_subprocess_exec(
            *self._command, "check", "--json", "--env-file", str(env_file),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
            env={name: self._environ[name] for name in _CHILD_ENV if name in self._environ},
            start_new_session=True,  # 자식이 부른 docker까지 함께 끝내려고 묶는다
        )  # fmt: skip
        self._process = process
        try:
            if self._closing:
                _kill(process)
            out, _ = await asyncio.wait_for(process.communicate(), timeout=self._timeout)
        except TimeoutError:
            _kill(process)  # 자식이 먼저 끝나고 docker만 남았어도 묶음째 끝낸다
            raise
        finally:
            self._process = None
            if process.returncode is None:
                _kill(process)
                await process.wait()
        return int(process.returncode or 0), out


def _judge(answer: dict[str, Any], code: int, body: Mapping[str, Any], differing: list[str]) -> dict[str, Any]:
    """확인한 것만 same이다. 다름이 하나라도 있으면 모름보다 먼저다."""
    findings = list(body["findings"])
    if differing:
        findings.append({"code": "stale_settings", "reach": "no"})
        answer["problems"].append(
            f"떠 있는 엔진 API가 쓰는 경로가 지금의 환경 변수 파일과 다르다({', '.join(differing)}). 엔진 API를 다시 띄운다."
        )
    answer["findings"] = findings
    for status, reach in (("different", "no"), ("unknown", "unknown"), ("unknown", None)):
        found = next((item["code"] for item in findings if item["reach"] == reach), None)
        if found is not None:
            return {**answer, "status": status, "reason": found}
    if (
        code == 0 and body["state"] == "running" and body["stop_reach"] == "yes"
        and body["container"] in ("running", "stopped")
        and not body["problems"]  # 응답에서 뺀 글도 센다
        and body["settings"]["risk_settings"] is not None
    ):  # fmt: skip
        return {**answer, "status": "same", "reason": None}
    return answer


def _read(out: bytes) -> dict[str, Any] | None:
    """check의 답. 칸이 없거나(옛 check) 모양이 다르거나 stop_reach와 findings가 서로 맞지 않으면 None."""
    try:
        body = json.loads(out.decode("utf-8").strip().splitlines()[-1])
        settings, findings, reach = body["settings"], body["findings"], body["stop_reach"]
        is_whole = (
            isinstance(body["state"], str)
            and isinstance(body["container"], str | None)
            and all(_is_texts(body[name]) for name in ("problems", "warnings"))
            and reach in _REACHES
            and isinstance(findings, list)
            and all(set(item) == {"code", "reach"} and isinstance(item["code"], str) for item in findings)
            and (settings is None or all(isinstance(settings[name], str | None) for name in _PATHS))
        )
        reaches = [item["reach"] for item in findings]
    except (ValueError, IndexError, KeyError, TypeError, RecursionError):
        return None
    if not is_whole or any(item not in ("no", "unknown", None) for item in reaches):
        return None
    if ("no" in reaches) != (reach == "no") or (reach == "yes" and "unknown" in reaches):
        return None
    if settings is not None:
        settings = {name: settings[name] for name in _PATHS}
    return {**body, "settings": settings}


def _is_texts(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)


def _valid_accounts(value: object) -> bool:
    if not isinstance(value, dict) or set(value) != {"paper", "live"}:
        return False
    for account in value.values():
        if not isinstance(account, dict) or set(account) != {"halt", "auto_trading"}:
            return False
        for result in account.values():
            if not isinstance(result, dict) or set(result) != {"status", "code"}:
                return False
            status, code = result["status"], result["code"]
            if status not in ("same", "different", "unknown"):
                return False
            if code is not None and (not isinstance(code, str) or not re.fullmatch(r"[a-z_]+", code)):
                return False
    return True


def _is_shown(text: str) -> bool:
    return set(_NAME.findall(text)) <= _SHOWN_NAMES


def _names_to_fix(problems: Sequence[str]) -> list[str]:
    """값이 섞여 뺀 글 가운데 어느 변수의 탓인지 확실한 것. 값 없이 이름만 말한다."""
    found = [_BAD_PATH.match(text) for text in problems if not _is_shown(text)]
    return [f"환경 변수 파일의 {match[1]}는 절대 경로여야 한다." for match in found if match and match[1] in _PATH_NAMES]


def _real(path: str | Path | None) -> str | None:
    return None if path is None else os.path.realpath(path)


def _kill(process: asyncio.subprocess.Process) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(process.pid, signal.SIGKILL)
