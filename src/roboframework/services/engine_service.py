"""엔진 API를 앱과 따로 켜 두는 사용자 systemd 서비스를 깔고, 바꾸고, 보고, 지운다. 이 단위와 엔진 폴더만 만지고 지운다.

토큰은 떴는지 보려고 읽기만 하고 어디에도 쓰지 않는다. 다른 프로세스를 끄지 않는다.

@doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
"""

import contextlib
import fcntl
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TextIO

from roboframework.services.docker_cleanup import CleanupPaths, CommandMissingError, CommandResult, _write_private
from roboframework.services.engine_api import (
    EXIT_BAD_SETTINGS, EXIT_MISMATCH, EXIT_PORT_IN_USE, EXIT_RUNNING, HOST, KNOWN_NAMES, TRADING_DIR,
    api_running, port_free, read_env_file,
)  # fmt: skip
from roboframework.services.telegram_folder import sync_folder

UNIT = "roboframework-engine-api.service"
SIDES = ("a", "b")
# 엔진 폴더가 이 도구의 것이라는 표. 없는데 다른 것이 들어 있으면 아무것도 지우지 않는다(19.3).
MARK_NAME = "roboframework-engine-folder"
PORTS = range(1024, 65536)
EXIT_OK, EXIT_FAILED = 0, 1
# 셸에서 정해져 단위로 옮기는 값(19.2). PATH는 docker와 systemctl의 폴더로 따로 만든다.
CARRIED = ("DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME")
_PYTHON_NAMES = ("PYTHONPATH", "PYTHONHOME", "VIRTUAL_ENV")
# 엔진의 키 목록(api/keys.py)에 아직 없는 실전 주문용 키.
_LIVE_ORDER_KEYS = ("KIS_LIVE_ORDER_APP_KEY", "KIS_LIVE_ORDER_APP_SECRET", "KIS_LIVE_ORDER_ACCOUNT_NO")
# 일회용 서비스에 그대로 옮기지 않는 줄. 나머지(NoNewPrivileges 따위)는 새 단위의 것을 그대로 준다.
_NOT_COPIED = frozenset(
    {"Type", "ExecStart", "Restart", "RestartSec", "KillMode", "TimeoutStopSec", "Environment", "WorkingDirectory"}
)
READY_SECONDS, STEADY_SECONDS = 60.0, 10.0
_BUILD_SECONDS, _CALL_SECONDS = 1800.0, 120.0
_COMPARED_PARTS = ("state", "container", "stop_reach", "settings", "token_file")
MEANINGS = {
    0: "정상으로 끝남", EXIT_BAD_SETTINGS: ".env의 설정이 틀렸거나 폴더가 없음", EXIT_RUNNING: "다른 엔진 API가 이미 떠 있음",
    EXIT_PORT_IN_USE: "포트를 다른 프로그램이 씀", EXIT_MISMATCH: "매매 컨테이너와 폴더가 다름",
}  # fmt: skip
NOT_UP_TEXT = (
    "엔진 API가 뜨지 않는다! 앱의 화면과 앱의 긴급 정지를 쓸 수 없다.\n"
    "- 지금 멈춰야 하면 텔레그램에서 /halt 를 보낸다.\n"
    f"- 까닭은 journalctl --user -u {UNIT} 에 있다.\n"
    f"- 급하면 systemctl --user disable --now {UNIT} 로 끄고 저장소에서 engine-api run 으로 띄운다."
)

_GAP_TEXT = (
    "앱의 긴급 정지가 닿지 않는다. 보통 몇 초이고, {side} 뜨지 않으면 1~2분이다. "
    "그 사이에 멈춰야 하면 텔레그램에서 /halt 를 보낸다."
)
RESTART_TEXT = f"지금부터 엔진 API를 새 판으로 다시 띄운다. {_GAP_TEXT.format(side='새 판이')}"
BACK_TEXT = f"앞의 판으로 되돌리며 엔진 API를 다시 띄운다. {_GAP_TEXT.format(side='앞의 판도')}"
_THEN_RECOVER = (
    "- 까닭(디스크의 빈자리, systemd)을 고친 뒤 engine-api update --recover 를 한다. "
    "그 전에 서비스가 다시 뜨면 어느 판이 뜰지 모른다."
)
STILL_RUNS_TEXT = f"엔진 API는 지금 돌고 있고 앱의 긴급 정지도 된다. 끄지 않는다.\n{_THEN_RECOVER}"
# 우리 쪽의 프로세스가 포트를 듣지만 지금의 토큰으로 답하지 않는 때. .env의 계좌 폴더를 바꾸면 이렇다.
UNSURE_TEXT = (
    "엔진 API는 지금 돌고 있지만 답을 확인하지 못했다. 앱의 긴급 정지가 되는지 모른다. 끄지 않는다.\n"
    "- 지금 멈춰야 하면 텔레그램에서 /halt 를 보낸다.\n"
    "- .env의 계좌 폴더를 바꿨으면 토큰 파일의 자리가 달라져서다. 다시 띄워야 새 값을 쓴다.\n"
    f"{_THEN_RECOVER}"
)


def _unset_names() -> tuple[str, ...]:
    """서비스가 받지 않을 이름. 값은 .env에서만 오므로 systemd가 물려받은 옛 값과 키를 지운다."""
    # 키 목록은 api의 것 하나만 둔다. 웹 묶음이 있어야 읽히므로 단위를 만들 때만 가져온다.
    from roboframework.api.keys import KEYS

    return tuple(dict.fromkeys((*_PYTHON_NAMES, *KNOWN_NAMES, *KEYS, *_LIVE_ORDER_KEYS)))


class ToolError(Exception):
    """이 도구가 멈춘 까닭. 글에 토큰과 키는 없다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """

    def __init__(self, text: str, code: int = EXIT_FAILED) -> None:
        super().__init__(text)
        self.code = code


class Runner(Protocol):
    """명령 하나를 셸 없이 돌리는 것. 시험은 가짜를 준다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """

    def __call__(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None, timeout: float = ...
    ) -> CommandResult: ...


def run_command(
    args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None, timeout: float = _CALL_SECONDS
) -> CommandResult:
    """명령을 돌린다. 실행 파일이 없으면 CommandMissingError다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    try:
        done = subprocess.run(
            list(args), cwd=cwd, env=None if env is None else dict(env), timeout=timeout,
            capture_output=True, text=True, errors="replace", check=False, stdin=subprocess.DEVNULL,
        )  # fmt: skip
    except FileNotFoundError as error:
        raise CommandMissingError(f"{args[0]} not found") from error
    except subprocess.TimeoutExpired:
        return CommandResult(124, "", f"{args[0]} did not finish in {timeout:.0f}s")
    return CommandResult(done.returncode, done.stdout, done.stderr)


def fetch_health(port: int, token: str) -> bool:
    """그 토큰으로 부른 `/v1/health`가 ok인가. 프록시를 거치지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    connection = http.client.HTTPConnection(HOST, port, timeout=3)
    try:
        connection.request("GET", "/v1/health", headers={"Authorization": f"Bearer {token}"})
        answer = connection.getresponse()
        return answer.status == 200 and json.loads(answer.read(65536)).get("status") == "ok"
    except (OSError, http.client.HTTPException, ValueError, AttributeError):
        return False
    finally:
        connection.close()


@dataclass(frozen=True)
class UnitValues:
    """단위 파일에서 깔 때 정해지는 값. 나머지는 판이 정한다.

    @doc: knowledge/semantic/design/Deploy.md#192-단위-파일
    """

    root: Path
    env_file: Path
    port: int
    environment: tuple[tuple[str, str], ...]

    def text(self) -> str:
        """이 판의 단위 파일. 쓸 수 없는 글자가 든 값이면 ToolError다."""
        root, env_file = _quoted(self.root), _quoted(self.env_file)
        return "\n".join([
            "[Unit]",
            f"Description=RoboFramework engine API ({HOST})",
            "StartLimitIntervalSec=0",
            "",
            "[Service]",
            "Type=exec",
            f"WorkingDirectory={root}",
            *(f'Environment="{name}={_quoted(value)}"' for name, value in self.environment),
            'Environment="PYTHONSAFEPATH=1"',
            f"UnsetEnvironment={' '.join(_unset_names())}",
            f'ExecStart="{root}/current/bin/python" -m roboframework.services engine-api run '
            f'--env-file "{env_file}" --port {self.port} --json',
            "Restart=on-failure",
            "RestartSec=60s",
            "KillMode=process",
            "TimeoutStopSec=20s",
            "NoNewPrivileges=yes",
            "",
            "[Install]",
            "WantedBy=default.target",
            "",
        ])  # fmt: skip

    @classmethod
    def parse(cls, text: str) -> "UnitValues":
        """깔린 단위 파일에서 값을 읽는다. 다른 판이 쓴 것도 읽는다. 모양이 다르면 ToolError다."""
        found = re.search(
            r'^ExecStart="(/.+)/current/bin/python" -m roboframework\.services engine-api run '
            r'--env-file "(/.+)" --port (\d+) --json$', text, re.MULTILINE,
        )  # fmt: skip
        if found is None:
            raise ToolError(
                f"{UNIT}이 이 도구가 쓴 모양이 아니다. 손으로 고쳤으면 되돌린다. "
                f"아니면 systemctl --user disable --now {UNIT} 로 끄고 그 파일을 지운 뒤 다시 깐다."
            )
        pairs = [(name, _plain(value)) for name, value in re.findall(r'^Environment="([A-Z_]+)=(.*)"$', text, re.MULTILINE)]
        return cls(
            Path(_plain(found[1])), Path(_plain(found[2])), int(found[3]),
            tuple(pair for pair in pairs if pair[0] == "PATH" or pair[0] in CARRIED),
        )  # fmt: skip


def _quoted(value: object) -> str:
    text = str(value)
    if any(letter in '"\\$' or not letter.isprintable() for letter in text):
        raise ToolError(f"단위 파일에 쓸 수 없는 글자(따옴표, 역빗금, $, 줄바꿈)가 든 값이다: {text!r}", EXIT_BAD_SETTINGS)
    return text.replace("%", "%%")


def _plain(value: str) -> str:
    return value.replace("%%", "%")


@dataclass(frozen=True)
class Places:
    """엔진 폴더와 단위 파일의 자리.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """

    root: Path
    unit: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "Places":
        """셸의 XDG 폴더로 정한다. 이미 깔렸으면 엔진 폴더는 단위 파일에 적힌 것이다."""
        home = environ.get("HOME", "").strip()
        config = environ.get("XDG_CONFIG_HOME") or f"{home}/.config"
        data = environ.get("XDG_DATA_HOME") or f"{home}/.local/share"
        if not os.path.isabs(config) or not os.path.isabs(data):
            raise ToolError("HOME, XDG_CONFIG_HOME, XDG_DATA_HOME은 절대 경로여야 한다", EXIT_BAD_SETTINGS)
        unit = Path(config, "systemd", "user", UNIT)
        root = Path(os.path.realpath(data), "roboframework", "engine")
        if unit.exists():
            root = UnitValues.parse(unit.read_text(encoding="utf-8")).root
        return cls(root, unit)

    @property
    def current(self) -> Path:
        """켤 때 쓰는 쪽을 가리키는 링크."""
        return self.root / "current"

    @property
    def record(self) -> Path:
        """끝나지 않은 업데이트의 기록."""
        return self.root / "update.json"

    @property
    def previous_unit(self) -> Path:
        """단위를 바꾸는 업데이트가 남긴 앞의 단위."""
        return self.root / "unit.previous"

    def python(self, side: str) -> Path:
        """그 쪽의 파이썬."""
        return self.root / side / "bin" / "python"

    def built(self, side: str) -> Path:
        """그 쪽을 다 만든 뒤에만 있는 기록(커밋, 시각)."""
        return self.root / f"{side}.json"

    def side(self) -> str | None:
        """`current`가 가리키는 쪽."""
        with contextlib.suppress(OSError):
            name = os.readlink(self.current)
            return name if name in SIDES else None
        return None


class EngineTool:
    """깔기, 업데이트, 상태, 지우기. 바깥과 닿는 것(명령, /proc, 시계, HTTP)은 시험이 바꿔 준다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """

    def __init__(
        self,
        environ: Mapping[str, str],
        *,
        run: Runner = run_command,
        proc: Path = Path("/proc"),
        health: Callable[[int, str], bool] = fetch_health,
        is_port_free: Callable[[int], bool] = port_free,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
        which: Callable[..., str | None] = shutil.which,
        say: Callable[[str], None] = print,
    ) -> None:
        self.environ, self.places = environ, Places.from_env(environ)
        self._run, self._proc, self._health, self._is_port_free = run, proc, health, is_port_free
        self._sleep, self._monotonic, self._which, self._say = sleep, monotonic, which, say

    # ---- 네 명령 ----

    def install(self, env_file: Path, port: int, repo: Path, *, dry_run: bool = False) -> None:
        """환경을 만들고, 두 번 확인하고, 단위를 켠다. 실패하면 단위 없는 상태로 되돌린다."""
        if self.places.unit.exists():
            raise ToolError("이미 깔려 있다. 새 판은 engine-api update 로, 다시 깔려면 uninstall 뒤에 한다.")
        if port not in PORTS:
            raise ToolError(f"포트는 {PORTS.start}~{PORTS.stop - 1}만 받는다: {port}", EXIT_BAD_SETTINGS)
        values = UnitValues(self.places.root, env_file, port, self._unit_environment())
        text = values.text()
        self._refuse_odd_folder()
        if dry_run:
            self._say(f"# 만들 파일 {self.places.unit}\n{text}\n# 그 뒤에 부를 명령(지금은 아무것도 하지 않았다)")
            self._say(f"systemctl --user daemon-reload\nsystemctl --user enable --now {UNIT}")
            return
        with self._locked():
            if self.places.unit.exists() or self.places.record.exists():
                raise ToolError("그 사이에 다른 도구가 깔았거나 끊긴 업데이트가 남아 있다. engine-api status 를 본다.")
            self._refuse_other_api(env_file)
            if not self._is_port_free(port):
                raise ToolError(f"{HOST}:{port}을 다른 프로그램이 쓴다. 바꾼 것은 없다.", EXIT_PORT_IN_USE)
            side = next(side for side in SIDES if side != self.places.side())
            self._build(side, repo, "HEAD")
            text = self._new_unit(side, text)
            self._check_twice(side, text, values)
            before = self._token_stamp(env_file)
            try:
                self._point_to(side)
                _write_private(self.places.unit, text)
                sync_folder(self.places.unit.parent)
                self._systemctl("daemon-reload")
                self._systemctl("enable", "--now", UNIT)
                why = self._wait_up(side, values, before_pid=0, before_token=before)
                if why is not None:
                    raise ToolError(f"떴는지 확인하지 못했다: {why}")
            except (ToolError, OSError, KeyboardInterrupt) as error:
                problems = self._remove_unit()
                rest = f"되돌리기도 다 하지 못했다: {'; '.join(problems)}" if problems else "되돌렸다. 엔진 API는 깔기 전처럼 없다."
                if self.places.unit.exists():
                    # 끄지 못했으면 단위를 남긴다. 파일이 없으면 끄는 명령도 듣지 않는다.
                    rest += (
                        f"\n서비스가 아직 켜져 있을 수 있다. systemctl --user disable --now {UNIT} 로 끄고 "
                        "engine-api uninstall 을 한 뒤 다시 깐다."
                    )
                else:
                    self.places.current.unlink(missing_ok=True)
                raise ToolError(f"깔지 못했다: {str(error) or '사람이 멈췄다'}\n{rest}") from error
        token = self._token_file(env_file)
        self._say(f"엔진 API가 떴다. 앱의 연결 설정에 넣을 것:\n주소: http://{HOST}:{port}\n토큰 파일: {token}")

    def update(self, repo: Path, ref: str = "HEAD") -> None:
        """쉬는 쪽에 새 판을 만들어 바꾼다. 뜨지 않으면 앞의 판으로 되돌리고 ToolError다."""
        self._installed()
        with self._locked():
            values = self._installed()
            if self.places.record.exists():
                raise ToolError("끊긴 업데이트가 있다. 먼저 engine-api update --recover 를 한다.")
            old = self.places.side()
            if old is None:
                raise ToolError("current 링크가 없거나 틀렸다. uninstall 뒤에 다시 깐다.")
            self._refuse_other_api(values.env_file)
            new = next(side for side in SIDES if side != old)
            commit = self._build(new, repo, ref)
            before_text = self.places.unit.read_text(encoding="utf-8")
            text = self._new_unit(new, before_text)
            self._check_twice(new, text, values)
            main = self._main_pid()
            self._refuse_users(self.places.current, "current로 뜬", ignore={main})
            is_changed, is_asked = text != before_text, False
            record = {"from": old, "to": new, "commit": commit, "unit_changed": is_changed, "started_at": _now()}
            try:
                self.places.previous_unit.unlink(missing_ok=True)
                if is_changed:
                    _write_private(self.places.previous_unit, before_text)
                _write_private(self.places.record, json.dumps(record) + "\n")
                sync_folder(self.places.root)
                if is_changed:
                    _write_private(self.places.unit, text)
                    sync_folder(self.places.unit.parent)
                    self._systemctl("daemon-reload")
                before_token = self._token_stamp(values.env_file)
                self._point_to(new)
                self._say(RESTART_TEXT)
                is_asked = True
                self._systemctl("restart", UNIT)
                why = self._wait_up(new, values, before_pid=main, before_token=before_token)
            except (ToolError, OSError) as error:
                why = str(error)
            if why is None:
                self._forget()
                self._say(f"업데이트했다: {commit[:12]} ({new} 쪽)")
                return
            if not self.places.record.exists():
                raise ToolError(f"업데이트하지 못했다: {why}\n바꾼 것은 없다. 돌던 것은 그대로다.")
            back, _ = self._go_back(record, values, is_asked=is_asked)
            if back is not None and (running := self._still_runs(values)):
                raise ToolError(f"업데이트하지 못했고({why}) 제자리로 돌리지도 못했다({back}).\n{running}")
            if back is not None:
                raise ToolError(
                    f"업데이트하지 못했고({why}) 앞의 것도 뜨지 않는다({back}).\n{NOT_UP_TEXT}\n"
                    "- 까닭을 고친 뒤 engine-api update --recover 를 한다."
                )
            self._forget()
            raise ToolError(f"업데이트하지 못했고 앞의 것이 돈다: {why}")

    def recover(self) -> None:
        """끊긴 업데이트를 마무리한다. 앞의 판도 뜨지 않으면 제자리로만 돌려 두고 기록을 지운 뒤 ToolError다."""
        self._installed()
        with self._locked():
            values = self._installed()
            if not self.places.record.exists():
                self._say("끊긴 업데이트가 없다.")
                return
            record = self._read_record()
            if self._is_from(self._main_pid(quiet=True), record["to"]) and self.places.side() == record["to"]:
                why = self._wait_up(record["to"], values, before_pid=0, before_token=None)
                if why is None:
                    self._forget()
                    self._say(f"새 판({record['to']} 쪽)이 떠 있다. 업데이트를 마쳤다.")
                    return
            why, is_tried = self._go_back(record, values, is_asked=False)
            if why is None:
                self._forget()
                self._say(f"앞의 판({record['from']} 쪽)으로 되돌렸고 떠 있다. 업데이트는 되지 않았다.")
                return
            if running := self._still_runs(values):
                raise ToolError(f"끝맺지 못했다: {why}\n{running}")
            if not is_tried or self.places.side() != record["from"] or not self._is_unit_back(record):
                raise ToolError(f"되돌리지 못했다: {why}\n{NOT_UP_TEXT}\n- 까닭을 고친 뒤 engine-api update --recover 를 다시 한다.")
            # 여기서 기록을 남기면 update가 막혀 갇힌다(19.3).
            self._forget()
            with contextlib.suppress(ToolError):
                status = _number(self._show().get("ExecMainStatus"))
                why = f"{why}\n마지막 종료 코드 {status}: {_meaning(status)}"
            raise ToolError(
                f"되돌리기는 끝났고 엔진 API는 뜨지 않는다: {why}\n{NOT_UP_TEXT}\n"
                "- 까닭을 고치면 1분 안에 저절로 뜬다. 코드가 까닭이면 engine-api update --ref <고친 커밋> 을 한다."
            )

    def status(self) -> dict[str, Any]:
        """지금의 모습. 아무것도 바꾸지 않고 토큰을 읽지 않는다."""
        places = self.places
        if not places.unit.exists():
            return {"installed": False, "engine_folder": str(places.root), "engine_folder_exists": places.root.exists()}
        values = self._installed()
        try:
            shown, problem = self._show(), None
        except ToolError as error:
            shown, problem = {}, str(error)
        pid, status, side = _number(shown.get("MainPID")) or 0, _number(shown.get("ExecMainStatus")), places.side()
        token = self._token_file(values.env_file)
        built = _read_json(places.built(side)) if side is not None else {}
        update = _read_json(places.record) if places.record.exists() else None
        return {
            "installed": True, "enabled": shown.get("UnitFileState") == "enabled", "active": shown.get("ActiveState"),
            "main_pid": pid or None, "last_exit": status, "last_exit_meaning": _meaning(status), "side": side,
            "commit": built.get("commit"), "built_at": built.get("built_at"), "address": f"http://{HOST}:{values.port}",
            "env_file": str(values.env_file), "token_file": None if token is None else str(token),
            "token_file_exists": token is not None and token.exists(), "lock_owner": self._lock_owner(token, pid),
            "interrupted_update": update, "engine_folder": str(places.root), "problem": problem,
        }  # fmt: skip

    def uninstall(self) -> None:
        """끄고 단위와 엔진 폴더만 지운다. 폴더를 쓰는 것이 있으면 지우지 않는다."""
        if not self.places.unit.exists() and not self.places.root.exists():
            self._say("깔려 있지 않다.")
            return
        with self._locked():
            timer = CleanupPaths.from_env(self.environ).service_file
            with contextlib.suppress(FileNotFoundError):
                if str(self.places.root) in _plain(timer.read_text(encoding="utf-8", errors="replace")):
                    raise ToolError(
                        "Docker 정리의 예약이 이 파이썬을 쓴다. 먼저 저장소에서 docker-cleanup disable 을 하거나 "
                        "enable 로 저장소의 파이썬에 다시 건다. 지운 것은 없다."
                    )
            self._refuse_users(self.places.root, "엔진 폴더로 뜬", ignore={self._main_pid(quiet=True)}, patience=5)
            if self.places.unit.exists():
                self._systemctl("disable", "--now", UNIT)
            self._refuse_users(self.places.root, "엔진 폴더로 뜬(서비스는 껐다)", patience=5)
            if self.places.unit.exists():
                self.places.unit.unlink()
                self._systemctl("daemon-reload")
            self._delete_folder()
        self._say("엔진 API의 서비스와 엔진 폴더를 지웠다. .env와 계좌 폴더, 키 저장소는 그대로다.")

    # ---- 만들기와 확인 ----

    def _build(self, side: str, repo: Path, ref: str) -> str:
        """커밋의 파일만으로 그 쪽의 환경을 새로 만들고 커밋을 돌려준다."""
        target = self.places.root / side
        self._refuse_users(target, "쉬는 쪽을 쓰는")
        commit = self._call(
            ["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"],
            f"커밋 {ref}을 저장소에서 찾지 못했다",
        ).stdout.strip()
        # 하위 폴더에서 불러도 저장소 전체를 꺼낸다.
        top = self._call(["git", "-C", str(repo), "rev-parse", "--show-toplevel"], "저장소를 찾지 못했다").stdout.strip()
        left = self._call(
            ["git", "--no-optional-locks", "-C", top, "status", "--porcelain", "--untracked-files=all"], "고친 파일을 세지 못했다"
        ).stdout.splitlines()
        if left:
            self._say(f"주의: 커밋되지 않은 파일 {len(left)}개(새 파일 포함)는 들어가지 않는다. 넣으려면 멈추고 먼저 커밋한다.")
        self.places.built(side).unlink(missing_ok=True)
        for old in (target, *self.places.root.glob("source-*")):
            if old.exists():
                shutil.rmtree(old)
        self._say(f"커밋 {commit[:12]}의 환경을 {side} 쪽에 만든다. 처음이면 몇 분 걸린다.")
        with tempfile.TemporaryDirectory(prefix="source-", dir=self.places.root) as folder:
            source, archive = Path(folder, "tree"), Path(folder, "tree.tar")
            source.mkdir()
            self._call(
                ["git", "-C", top, "archive", "--format=tar", f"--output={archive}", commit], "커밋의 파일을 꺼내지 못했다"
            )
            with tarfile.open(archive) as files:
                files.extractall(source, filter="data")
            environment = {name: value for name, value in self.environ.items() if name not in _PYTHON_NAMES}
            environment["UV_PROJECT_ENVIRONMENT"] = str(target)
            self._call(
                ["uv", "sync", "--locked", "--no-dev", "--no-editable", "--extra", "api"],
                "환경을 만들지 못했다", cwd=source, env=environment, timeout=_BUILD_SECONDS,
            )  # fmt: skip
        if not self.places.python(side).exists():
            raise ToolError("만든 환경에 파이썬이 없다")
        _write_private(self.places.built(side), json.dumps({"commit": commit, "built_at": _now()}) + "\n")
        return commit

    def _new_unit(self, side: str, text: str) -> str:
        """새 환경의 코드가 만드는 단위 파일. 깔 때 정해지는 값은 준 글의 것 그대로여야 한다."""
        asked = self.places.root / "unit.asked"
        _write_private(asked, text)
        command = [str(self.places.python(side)), "-m", "roboframework.services", "engine-api", "unit"]
        try:
            done = self._call(
                [*command, "--unit-file", str(asked)], "그 커밋에 이 도구가 없거나 단위 파일을 만들지 못했다",
                cwd=self.places.root, env=self._shell_environment(),
            )  # fmt: skip
        finally:
            asked.unlink(missing_ok=True)
        if UnitValues.parse(done.stdout) != UnitValues.parse(text):
            raise ToolError("새 판이 만든 단위 파일의 폴더나 포트가 지금 것과 다르다. 바꾸지 않았다.")
        return done.stdout

    def _check_twice(self, side: str, text: str, values: UnitValues) -> None:
        """셸에서, 그리고 단위와 같은 환경의 일회용 서비스에서 확인해 통째로 견준다. 어긋나면 이름만 말하고 ToolError다."""
        command = [
            str(self.places.python(side)), "-m", "roboframework.services", "engine-api", "check", "--show-passed", "--json",
            "--env-file", str(values.env_file), "--port", str(values.port),
        ]  # fmt: skip
        copied = [line for line in _section(text, "Service") if line.split("=", 1)[0] not in _NOT_COPIED]
        carried = re.findall(r'^Environment="([A-Z_]+=.*)"$', text, re.MULTILINE)
        once = [
            "systemd-run", "--user", "--wait", "--pipe", "--collect", "--quiet", "--service-type=exec",
            f"--working-directory={self.places.root}", *(f"--setenv={_plain(pair)}" for pair in carried),
            *(f"--property={line}" for line in copied), "--", *command,
        ]  # fmt: skip
        try:
            shell = self._run(command, cwd=self.places.root, env=self._shell_environment(), timeout=_CALL_SECONDS)
            unit = self._run(once, timeout=_CALL_SECONDS)
        except CommandMissingError as error:
            raise ToolError(f"확인을 돌리지 못했다: {error}") from None
        ours, theirs = _answer(shell, "셸"), _answer(unit, "일회용 서비스")
        different = [part for part in _COMPARED_PARTS if ours.get(part) != theirs.get(part)]
        left, right = _codes(ours), _codes(theirs)
        if left != right:
            different.append(f"findings({', '.join(sorted(left ^ right))})")
        passed, given = ours.get("passed") or {}, theirs.get("passed") or {}
        different += sorted(name for name in passed.keys() | given.keys() if passed.get(name) != given.get(name))
        if different:
            raise ToolError(
                f"지금 셸과 서비스의 결과가 다르다: {', '.join(different)}. "
                "셸에만 있는 값이면 .env로 옮기거나 셸에서 지운 뒤 다시 한다. "
                "docker가 서비스에서 돌지 않는 때(snap)도 여기 걸린다. 서비스는 바꾸지 않았다."
            )
        code = shell.returncode or unit.returncode
        if code != 0:
            why = " ".join(map(str, ours.get("problems") or []))
            raise ToolError(f"확인이 통과하지 못했다({_meaning(code)}): {why}", code)
        if not passed or not given:
            raise ToolError("새 판의 확인이 넘길 값을 내지 않아 견줄 수 없다. 서비스는 바꾸지 않았다.")
        for warning in ours.get("warnings") or []:
            self._say(f"주의: {warning}")

    # ---- 떴는지 보기 ----

    def _wait_up(self, side: str, values: UnitValues, *, before_pid: int, before_token: object) -> str | None:
        """그 쪽의 엔진 API가 떴고 조금 뒤에도 같은 프로세스인가. 아니면 까닭이다."""
        end = self._monotonic() + READY_SECONDS
        while True:
            pid, why = self._look(side, values, before_pid, before_token)
            if pid:
                self._sleep(STEADY_SECONDS)
                again, why = self._look(side, values, before_pid, before_token)
                if again == pid:
                    return None
                why = why or "떴다가 다른 프로세스로 바뀌었다"
            if self._monotonic() >= end:
                return why
            self._sleep(1.0)

    def _look(self, side: str, values: UnitValues, before_pid: int, before_token: object) -> tuple[int, str]:
        shown = self._show()
        pid = _number(shown.get("MainPID")) or 0
        if shown.get("ActiveState") != "active" or not pid or pid == before_pid:
            status = _number(shown.get("ExecMainStatus"))
            return 0, f"단위가 새로 뜨지 않았다(마지막 종료 코드 {status}: {_meaning(status)})"
        if not self._is_from(pid, side):
            return 0, "단위의 프로세스가 그 환경의 엔진 API가 아니다"
        why = self._not_answering(pid, values, before_token)
        return (0, why) if why else (pid, "")

    def _not_answering(self, pid: int, values: UnitValues, before_token: object) -> str:
        """그 프로세스가 포트를 듣고 지금의 토큰으로 답하는가. 아니면 까닭이다. systemd에 묻지 않는다."""
        if not self._listens(pid, values.port):
            return f"{HOST}:{values.port}을 듣는 것이 단위의 프로세스가 아니거나 다른 주소에도 열렸다"
        token_file = self._token_file(values.env_file)
        stamp = self._token_stamp(values.env_file)
        if token_file is None or stamp is None or stamp == before_token:
            return "토큰 파일이 새로 쓰이지 않았다"
        try:
            token = token_file.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeDecodeError):
            return "토큰 파일을 읽지 못했다"
        if not (token.isascii() and token.isprintable()) or not self._health(values.port, token):
            return "/v1/health가 ok가 아니다"
        return ""

    def _runs(self, side: str, values: UnitValues) -> bool:
        """그 쪽의 엔진 API가 지금 돌며 답하는가. systemd가 답하지 않아도 안다."""
        pids = [pid for pid in self._users(self.places.root / side) if self._is_from(pid, side)]
        return any(not self._not_answering(pid, values, None) for pid in pids)

    def _still_runs(self, values: UnitValues) -> str | None:
        """실패한 뒤에도 어느 쪽이든 돌고 있고 조금 뒤에도 그러면 할 말. 돌고 있는 것을 끄라고 하지 않으려고 본다."""

        def listening() -> set[int]:
            return {pid for side in SIDES for pid in self._users(self.places.root / side)
                    if self._is_from(pid, side) and self._listens(pid, values.port)}  # fmt: skip

        if not (first := listening()):
            return None
        self._sleep(STEADY_SECONDS)
        if not first & listening():
            return None
        return STILL_RUNS_TEXT if any(self._runs(side, values) for side in SIDES) else UNSURE_TEXT

    def _is_from(self, pid: int, side: str) -> bool:
        words = self._command_line(pid)
        return bool(words) and words[0] == str(self.places.python(side)) and "roboframework.api" in words

    def _listens(self, pid: int, port: int) -> bool:
        """이 포트를 듣는 것이 그 프로세스의 루프백 소켓 하나뿐인가."""
        mine = set()
        with contextlib.suppress(OSError):
            for entry in (self._proc / str(pid) / "fd").iterdir():
                with contextlib.suppress(OSError):
                    mine.add(os.readlink(entry))
        places = []
        for name in ("tcp", "tcp6"):
            with contextlib.suppress(OSError):
                for line in (self._proc / "net" / name).read_text(encoding="ascii").splitlines()[1:]:
                    cells = line.split()
                    address, _, number = cells[1].rpartition(":")
                    if cells[3] == "0A" and int(number, 16) == port:
                        places.append((address, f"socket:[{cells[9]}]" in mine))
        return places == [("0100007F", True)]

    def _token_file(self, env_file: Path) -> Path | None:
        try:
            raw = read_env_file(env_file).get(TRADING_DIR, "").strip()
        except (OSError, UnicodeDecodeError):
            return None
        home = self.environ.get("HOME", "")
        folder = Path(home + raw[1:]) if raw == "~" or raw.startswith("~/") else Path(raw)
        return folder / "api" / "token" if folder.is_absolute() else None

    def _token_stamp(self, env_file: Path) -> tuple[int, int] | None:
        path = self._token_file(env_file)
        with contextlib.suppress(OSError):
            if path is not None:
                found = os.stat(path)
                return found.st_ino, found.st_mtime_ns
        return None

    # ---- 되돌리기 ----

    def _go_back(self, record: Mapping[str, Any], values: UnitValues, *, is_asked: bool) -> tuple[str | None, bool]:
        """앞의 쪽과 앞의 단위로 되돌려 다시 띄운다. 떴으면 None, 아니면 까닭과, 띄워 보기까지 했는가다.

        `is_asked`는 다시 띄우라고 했는가다. 하지 않았고 앞의 것이 그대로 돌면 파일만 되돌리고 끄지 않는다.
        """
        is_tried = False
        try:
            if not self.places.python(record["from"]).exists():
                return "앞의 환경이 없다", True
            if not self._is_unit_back(record):
                _write_private(self.places.unit, self.places.previous_unit.read_text(encoding="utf-8"))
                sync_folder(self.places.unit.parent)
            if self.places.side() != record["from"]:
                self._point_to(record["from"])
            if record["unit_changed"]:
                self._systemctl("daemon-reload")
            if not is_asked and self._runs(record["from"], values):
                return None, True
            self._say(BACK_TEXT)
            main, token = self._main_pid(), self._token_stamp(values.env_file)
            is_tried = True
            self._systemctl("restart", UNIT)
            return self._wait_up(record["from"], values, before_pid=main, before_token=token), True
        except (ToolError, OSError) as error:
            return str(error), is_tried

    def _is_unit_back(self, record: Mapping[str, Any]) -> bool:
        previous = self.places.previous_unit
        return not record["unit_changed"] or not previous.exists() or previous.read_bytes() == self.places.unit.read_bytes()

    def _read_record(self) -> dict[str, Any]:
        record = _read_json(self.places.record)
        if {str(record.get("from")), str(record.get("to"))} != set(SIDES) or not isinstance(record.get("unit_changed"), bool):
            raise ToolError(f"업데이트의 기록 {self.places.record}이 망가졌다. uninstall 뒤에 다시 깐다.")
        return record

    def _forget(self) -> None:
        # 기록을 먼저 지운다. 사이에 끊겨도 단위의 사본만 남고 다음 업데이트가 치운다.
        self.places.record.unlink(missing_ok=True)
        sync_folder(self.places.root)
        self.places.previous_unit.unlink(missing_ok=True)

    def _remove_unit(self) -> list[str]:
        """깔다 만 단위를 끄고 지운다. 끄지 못했으면 단위를 남긴다. 하지 못한 것을 돌려준다."""
        if not self.places.unit.exists():
            return []
        try:
            self._systemctl("disable", "--now", UNIT)
            self.places.unit.unlink(missing_ok=True)
            self._systemctl("daemon-reload")
        except (ToolError, OSError) as error:
            return [str(error)]
        return []

    def _delete_folder(self) -> None:
        root = self.places.root
        for path in (*(root / side for side in SIDES), *root.glob("source-*")):
            if path.exists():
                shutil.rmtree(path)
        names = ("current", ".current.new", "update.json", "unit.previous", "unit.asked", *(f"{side}.json" for side in SIDES))
        for name in (*names, "update.lock", MARK_NAME):  # 표를 맨 뒤에 지운다. 사이에 끊겨도 다시 지울 수 있다.
            (root / name).unlink(missing_ok=True)
        with contextlib.suppress(OSError):  # 우리 것이 아닌 파일이 있으면 폴더를 남긴다
            root.rmdir()

    # ---- 작은 것들 ----

    def _point_to(self, side: str) -> None:
        fresh = self.places.root / ".current.new"
        fresh.unlink(missing_ok=True)
        fresh.symlink_to(side)
        os.replace(fresh, self.places.current)
        sync_folder(self.places.root)

    @contextlib.contextmanager
    def _locked(self) -> Iterator[None]:
        """엔진 폴더를 만들고 잠금을 쥔다. 다른 것이 쥐고 있으면 기다리지 않고 ToolError다."""
        self._refuse_odd_folder()
        root = self.places.root
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        root.chmod(0o700)
        (root / MARK_NAME).touch(mode=0o600)
        with open(root / "update.lock", "a+b") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise ToolError("다른 engine-api install, update, uninstall이 도는 중이다. 바꾼 것은 없다.") from None
            yield

    def _refuse_odd_folder(self) -> None:
        """엔진 폴더의 이름과 자리가 이상하거나, 우리 것이라는 표 없이 다른 것이 들어 있으면 ToolError다. 보기만 한다."""
        root, stop = self.places.root, ""
        if self.places.unit.exists():
            stop = f"\n서비스만 끄려면 systemctl --user disable --now {UNIT} 를 한다."
        if root.parts[-2:] != ("roboframework", "engine"):
            raise ToolError(f"엔진 폴더의 이름(…/roboframework/engine)이 아니다: {root}. 바꾼 것은 없다.{stop}")
        real = os.path.realpath(root)
        if real != str(root):
            raise ToolError(
                f"엔진 폴더로 가는 길에 링크가 있다. 정해진 자리는 {root}, 실제 자리는 {real}이다. "
                "이러면 어느 프로세스가 이 폴더를 쓰는지 다 찾지 못하고, 지울 때 링크 너머의 폴더를 지운다. 그래서 멈췄다. "
                f"바꾼 것은 없다. 링크를 없애고 폴더를 정해진 자리에 두고 다시 한다.{stop}"
            )
        if not os.path.lexists(root):
            return
        if not root.is_dir() or root.stat().st_uid != os.getuid():
            raise ToolError(f"{root}가 폴더가 아니거나 다른 사용자의 것이다. 바꾼 것은 없다.{stop}")
        if not (root / MARK_NAME).is_file() and next(root.iterdir(), None) is not None:
            raise ToolError(
                f"{root}에 이 도구가 만들지 않은 것이 있다({MARK_NAME} 표가 없다). 지운 것은 없다. "
                f"무엇인지 보고 다른 곳으로 옮긴 뒤 다시 한다.{stop}"
            )

    def _installed(self) -> UnitValues:
        try:
            return UnitValues.parse(self.places.unit.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise ToolError("깔려 있지 않다. engine-api install 을 먼저 한다.") from None

    def _unit_environment(self) -> tuple[tuple[str, str], ...]:
        folders = []
        for name in ("docker", "systemctl"):
            found = self._which(name, path=self.environ.get("PATH"))
            if found is not None:
                folders.append(os.path.dirname(os.path.abspath(found)))
            elif name == "systemctl":
                raise ToolError("systemctl이 없다. systemd를 쓰는 Linux에서만 깐다.")
        path = ":".join(dict.fromkeys((*folders, "/usr/bin", "/bin")))
        return (("PATH", path), *((name, self.environ[name]) for name in CARRIED if self.environ.get(name, "").strip()))

    def _shell_environment(self) -> dict[str, str]:
        kept = {name: value for name, value in self.environ.items() if name not in _PYTHON_NAMES}
        return {**kept, "PYTHONSAFEPATH": "1"}

    def _refuse_other_api(self, env_file: Path) -> None:
        token = self._token_file(env_file)
        if token is None:
            raise ToolError(f"{env_file}에서 {TRADING_DIR}(절대 경로)를 읽지 못했다", EXIT_BAD_SETTINGS)
        if self._lock_owner(token, self._main_pid(quiet=True)) == "other":
            raise ToolError(
                "앱이나 사람이 띄운 엔진 API가 떠 있다. 먼저 그것을 끈다(앱을 닫거나 그 터미널에서 Ctrl+C). 바꾼 것은 없다.",
                EXIT_RUNNING,
            )

    def _lock_owner(self, token_file: Path | None, main_pid: int) -> str | None:
        """토큰 파일의 잠금을 쥔 것: unit, other, 없으면 None."""
        if token_file is None or not api_running(token_file):
            return None
        lock = token_file.with_name(token_file.name + ".lock")
        with contextlib.suppress(OSError):
            for entry in (self._proc / str(main_pid) / "fd").iterdir() if main_pid else ():
                with contextlib.suppress(OSError):
                    if os.path.samefile(entry, lock):
                        return "unit"
        return "other"

    def _refuse_users(self, folder: Path, what: str, *, ignore: set[int] | None = None, patience: int = 0) -> None:
        """그 폴더의 파이썬으로 떴거나 그 파일을 물고 있는 이 사용자의 프로세스가 있으면 ToolError다. 끄지 않는다."""
        users: list[int] = []
        for left in range(patience, -1, -1):
            users = [pid for pid in self._users(folder) if pid not in (ignore or set())]
            if not users:
                return
            if left:
                self._sleep(1.0)
        raise ToolError(
            f"{what} 프로세스가 있다(번호 {', '.join(map(str, users))}). Docker 정리가 도는 중이면 길게는 30분 걸린다. "
            "끝난 뒤에 다시 한다. 이 도구는 그것을 끄지 않는다. 이 명령은 저장소의 파이썬으로 부른다."
        )

    def _users(self, folder: Path) -> list[int]:
        start, found = f"{folder}/", []
        for entry in self._proc.iterdir():
            if not entry.name.isdigit():
                continue
            with contextlib.suppress(OSError):
                if entry.stat().st_uid != os.getuid():
                    continue
                words = self._command_line(int(entry.name))
                if words and words[0].startswith(start):
                    found.append(int(entry.name))
                elif f" {start}" in (entry / "maps").read_text(encoding="utf-8", errors="replace"):
                    found.append(int(entry.name))
        return sorted(found)

    def _command_line(self, pid: int) -> list[str]:
        try:
            raw = (self._proc / str(pid) / "cmdline").read_bytes()
        except OSError:
            return []
        return os.fsdecode(raw).rstrip("\0").split("\0") if raw else []

    def _show(self) -> dict[str, str]:
        names = "ActiveState,MainPID,ExecMainStatus,UnitFileState"
        text = self._systemctl("show", f"--property={names}", UNIT).stdout
        return dict(line.split("=", 1) for line in text.splitlines() if "=" in line)

    def _main_pid(self, *, quiet: bool = False) -> int:
        try:
            return _number(self._show().get("MainPID")) or 0
        except ToolError:
            if quiet:
                return 0
            raise

    def _systemctl(self, *args: str) -> CommandResult:
        return self._call(["systemctl", "--user", *args], f"systemctl --user {args[0]}이 실패했다")

    def _call(self, args: Sequence[str], what: str, **options: Any) -> CommandResult:
        try:
            done = self._run(args, **options)
        except CommandMissingError as error:
            raise ToolError(f"{what}: {error}") from None
        if done.returncode != 0:
            raise ToolError(f"{what}: {_last_line(done)}")
        return done


def _last_line(done: CommandResult) -> str:
    lines = [line.strip() for line in done.stderr.splitlines() if line.strip()]
    return lines[-1] if lines else f"종료 코드 {done.returncode}"


def _section(text: str, name: str) -> list[str]:
    lines, inside = [], False
    for line in text.splitlines():
        if line.startswith("["):
            inside = line == f"[{name}]"
        elif inside and "=" in line:
            lines.append(line)
    return lines


def _answer(done: CommandResult, where: str) -> dict[str, Any]:
    for line in reversed(done.stdout.splitlines()):
        with contextlib.suppress(ValueError):
            body = json.loads(line)
            if isinstance(body, dict) and "state" in body:
                return body
    raise ToolError(f"{where}에서 확인을 돌리지 못했다: {_last_line(done)}")


def _codes(answer: Mapping[str, Any]) -> set[str]:
    return {str(finding.get("code")) for finding in answer.get("findings") or [] if isinstance(finding, dict)}


def _number(text: object) -> int | None:
    try:
        return int(str(text))
    except ValueError:
        return None


def _meaning(status: int | None) -> str:
    return "모름" if status is None else MEANINGS.get(status, "저널을 본다")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def steady_python(python: str) -> str:
    """엔진 폴더의 `a`나 `b`의 파이썬이면 `current`를 거친 경로. 업데이트 뒤에도 맞게 예약에 적을 때 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    path = Path(python)
    if len(path.parents) > 4 and path.parents[1].name in SIDES and path.parents[2].parts[-2:] == ("roboframework", "engine"):
        steady = path.parents[2] / "current"
        if steady.is_symlink():
            return str(steady / path.parent.name / path.name)
    return python


def run_cli(
    action: str,
    *,
    environ: Mapping[str, str],
    env_file: Path | None = None,
    port: int = 8731,
    ref: str = "HEAD",
    recover: bool = False,
    dry_run: bool = False,
    as_json: bool = False,
    unit_file: Path | None = None,
    repo: Path | None = None,
    make: Callable[..., EngineTool] = EngineTool,
    out: TextIO | None = None,
) -> int:
    """`engine-api install|update|status|uninstall|unit`을 돌려 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    stream = sys.stdout if out is None else out

    def say(text: str) -> None:
        stream.write(text + "\n")
        stream.flush()

    try:
        if action == "unit":
            # 새 판의 코드가 만드는 단위 파일. install과 update가 새 환경의 파이썬으로 부른다.
            if unit_file is None:
                raise ToolError("--unit-file이 필요하다", EXIT_BAD_SETTINGS)
            stream.write(UnitValues.parse(unit_file.read_text(encoding="utf-8")).text())
            return EXIT_OK
        if not sys.platform.startswith("linux"):
            raise ToolError("systemd를 쓰는 Linux에서만 된다. Mac에는 깔지 않는다.")
        tool = make(environ, say=say)
        if action == "install":
            if env_file is None or not env_file.is_file():
                raise ToolError("환경 변수 파일이 없다. 저장소에서 부르거나 --env-file 로 준다.", EXIT_BAD_SETTINGS)
            tool.install(Path(os.path.abspath(env_file)), port, repo or Path.cwd(), dry_run=dry_run)
        elif action == "update":
            if recover:
                tool.recover()
            else:
                tool.update(repo or Path.cwd(), ref)
        elif action == "uninstall":
            tool.uninstall()
        else:
            report = tool.status()
            say(json.dumps(report, ensure_ascii=False) if as_json else _status_text(report))
    except (ToolError, OSError, UnicodeDecodeError, tarfile.TarError) as error:
        print(f"error: {error}", file=sys.stderr)
        return error.code if isinstance(error, ToolError) else EXIT_FAILED
    except KeyboardInterrupt:
        print("error: 사람이 멈췄다. engine-api status 로 지금 모습을 본다.", file=sys.stderr)
        return EXIT_FAILED
    return EXIT_OK


def _status_text(report: Mapping[str, Any]) -> str:
    if not report["installed"]:
        return "깔려 있지 않다. engine-api install 로 깐다."
    owner = {"unit": "이 서비스", "other": "다른 엔진 API(앱이나 사람이 띄움)", None: "없음"}[report["lock_owner"]]
    lines = [
        f"서비스: {report['active'] or '모름'}, 로그인하면 켜짐: {'예' if report['enabled'] else '아니오'}",
        f"마지막 종료 코드: {report['last_exit']} ({report['last_exit_meaning']})",
        f"판: {(report['commit'] or '모름')[:12]} ({report['side'] or '모름'} 쪽, 만든 때 {report['built_at'] or '모름'})",
        f"주소: {report['address']}",
        f"토큰 파일: {report['token_file'] or '모름'} ({'있음' if report['token_file_exists'] else '없음'})",
        f"떠 있는 엔진 API: {owner}",
    ]
    if report["interrupted_update"] is not None:
        lines.append("업데이트가 도중에 끊겼다. engine-api update --recover 를 한다.")
    if report["problem"]:
        lines.append(f"systemd에 묻지 못했다: {report['problem']}")
    return "\n".join(lines)
