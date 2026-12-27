"""엔진 API를 따로 켜는 도구: 가짜 systemd와 프로세스, 임시 폴더로 돌린다. 진짜 systemd에는 깔지 않는다.

@doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
"""

import fcntl
import io
import json
import os
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO, Any

import pytest

from roboframework.services import cli, docker_cleanup, engine_api, engine_service
from roboframework.services.docker_cleanup import CleanupPaths, CommandMissingError, CommandResult
from roboframework.services.engine_service import UNIT, EngineTool, ToolError, UnitValues, run_cli, run_command, steady_python

PORT = 18731
KEY = "s3cret-key-value"


class Killed(BaseException):
    """도구가 그 자리에서 죽었다.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """


class Machine:
    """임시 폴더의 컴퓨터 한 대: 저장소, .env, systemd, 프로세스, 시계.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.home, self.trading, self.repo, self.proc = (folder / name for name in ("home", "trading", "repo", "proc"))
        self.bin = folder / "bin"
        for path in (self.home, self.trading, self.repo, self.proc / "net", self.bin):
            path.mkdir(parents=True)
        for name in ("docker", "systemctl"):
            (self.bin / name).write_text("#!/bin/sh\n")
            (self.bin / name).chmod(0o755)
        self.env_file = self.repo / ".env"
        self.env_file.write_text(f"ROBOFRAMEWORK_TRADING_DIR={self.trading}\nKIS_APP_KEY={KEY}\n")
        self.shell = {"HOME": str(self.home), "PATH": f"{self.bin}:/usr/bin"}
        self.manager = {"HOME": str(self.home), "PATH": "/usr/bin"}  # 사용자 systemd가 물려받은 환경
        self.git("init", "-q")
        self.commit("첫 판")
        self.calls: list[list[str]] = []
        self.fail: dict[str, CommandResult] = {}
        self.said: list[str] = []
        self.token = self.trading / "api" / "token"
        self.loaded: str | None = None
        self.is_enabled, self.main, self.next_pid, self.last_exit = False, 0, 100, 0
        self.modes: dict[str, str] = {}  # 쪽마다 뜨는 모습. 없으면 잘 뜬다.
        self.unit_extra = ""  # 새 판의 코드가 단위에 더하는 줄
        self.is_docker_blocked = False  # snap처럼 서비스에서만 돌지 않음
        self.seconds = 0.0
        self.on_sleep: Callable[[], None] = lambda: None
        self.lock: IO[bytes] | None = None
        self.steps, self.kill_at = 0, -1
        self.listen([])

    # ---- 저장소 ----

    def git(self, *args: str) -> str:
        who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
        return subprocess.run(["git", "-C", str(self.repo), *who, *args], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, text: str) -> str:
        (self.repo / "code.py").write_text(text)
        self.git("add", "code.py")
        self.git("commit", "-q", "-m", "x")
        return self.git("rev-parse", "HEAD")

    # ---- 도구 ----

    def tool(self) -> EngineTool:
        return EngineTool(
            self.shell, run=self, proc=self.proc, health=self.health, is_port_free=lambda port: True, sleep=self.sleep,
            monotonic=lambda: self.seconds, which=shutil.which, say=self.said.append,
        )  # fmt: skip

    def install(self) -> None:
        self.tool().install(self.env_file, PORT, self.repo)

    def update(self, ref: str = "HEAD") -> None:
        self.tool().update(self.repo, ref)

    @property
    def root(self) -> Path:
        return self.home / ".local/share/roboframework/engine"

    @property
    def unit(self) -> Path:
        return self.home / ".config/systemd/user" / UNIT

    @property
    def record(self) -> Path:
        return self.root / "update.json"

    def side(self) -> str:
        return os.readlink(self.root / "current")

    def code_of(self, side: str) -> str:
        return (self.root / side / "code.py").read_text()

    def running(self) -> str | None:
        """단위의 프로세스가 뜬 쪽."""
        if not self.main:
            return None
        return Path((self.proc / str(self.main) / "cmdline").read_bytes().split(b"\0")[0].decode()).parts[-3]

    def changes(self) -> list[str]:
        """systemd를 바꾼 명령들."""
        return [" ".join(call[2:3]) for call in self.calls if call[0] == "systemctl" and call[2] != "show"]

    def snapshot(self) -> dict[str, bytes | str]:
        """단위, 링크, 두 쪽. 아무것도 바꾸지 않았는지 볼 때 쓴다."""
        found: dict[str, bytes | str] = {}
        for path in (self.unit, *sorted(self.root.rglob("*"))):
            if path.is_symlink():
                found[str(path)] = os.readlink(path)
            elif path.is_file() and path.name not in ("update.lock", engine_service.MARK_NAME):
                found[str(path)] = path.read_bytes()
        return found

    # ---- 바깥 ----

    def step(self) -> None:
        """도구가 바깥을 바꾸는 자리마다 센다. 정한 자리에서 죽는다."""
        self.steps += 1
        if self.steps == self.kill_at:
            raise Killed

    def sleep(self, seconds: float) -> None:
        self.seconds += seconds
        self.on_sleep()

    def __call__(
        self, args: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None, timeout: float = 0
    ) -> CommandResult:
        args = list(args)
        self.calls.append(args)
        self.step()
        found = next((result for words, result in self.fail.items() if f" {words} " in f" {' '.join(args)} "), None)
        if found is not None:
            return found
        if args[0] == "git":
            return run_command(args)
        if args[0] == "uv":
            assert cwd is not None and env is not None and not {"VIRTUAL_ENV", "PYTHONPATH"} & env.keys()
            target = Path(env["UV_PROJECT_ENVIRONMENT"])
            assert not target.exists()
            shutil.copytree(cwd, target)
            (target / "bin").mkdir()
            (target / "bin" / "python").write_text("")
            return CommandResult(0, "", "")
        if args[0] == "systemctl":
            return self.systemctl(*args[2:])
        if args[0] == "systemd-run":
            cut = args.index("--")
            given = dict(arg.removeprefix("--setenv=").split("=", 1) for arg in args[:cut] if arg.startswith("--setenv="))
            assert "--property=NoNewPrivileges=yes" in args and f"--working-directory={self.root}" in args
            (unset,) = [arg for arg in args if arg.startswith("--property=UnsetEnvironment=")]
            names = set(unset.removeprefix("--property=UnsetEnvironment=").split())
            environ = {name: value for name, value in {**self.manager, **given}.items() if name not in names}
            return self.python(args[cut + 1 :], environ, is_service=True)
        assert env is not None and cwd == self.root and env["PYTHONSAFEPATH"] == "1"
        return self.python(args, env)

    def python(self, args: list[str], environ: Mapping[str, str], *, is_service: bool = False) -> CommandResult:
        if not Path(args[0]).exists():
            raise CommandMissingError(args[0])
        out = io.StringIO()
        if args[4] == "unit":
            code = run_cli("unit", environ=environ, unit_file=Path(args[6]), out=out)
            return CommandResult(code, out.getvalue().replace("NoNewPrivileges=yes\n", f"NoNewPrivileges=yes\n{self.unit_extra}"), "")

        def docker(given: Sequence[str]) -> subprocess.CompletedProcess[str]:
            # 이 컴퓨터에 진짜로 깔린 docker(/usr/bin)는 보지 않는다.
            mine = [folder for folder in environ["PATH"].split(":") if folder.startswith(str(self.folder))]
            if shutil.which("docker", path=":".join(mine) or "/nowhere") is None:
                raise FileNotFoundError("docker")
            if is_service and self.is_docker_blocked:
                return subprocess.CompletedProcess(given, 1, "", "cannot run")
            return subprocess.CompletedProcess(given, 0, "", "")

        code = engine_api.run_cli(
            "check", env_file=Path(args[args.index("--env-file") + 1]), port=PORT, as_json=True, environ=environ, docker=docker,
            is_port_free=lambda port: True, show_passed="--show-passed" in args, out=out,
        )  # fmt: skip
        return CommandResult(code, out.getvalue(), "")

    # ---- systemd ----

    def systemctl(self, action: str, *args: str) -> CommandResult:
        if action == "show":
            state = "active" if self.main else "activating" if self.loaded else "inactive"
            enabled = "enabled" if self.is_enabled else "disabled"
            return CommandResult(
                0, f"ActiveState={state}\nMainPID={self.main}\nExecMainStatus={self.last_exit}\nUnitFileState={enabled}\n", ""
            )
        if action == "daemon-reload":
            self.loaded = self.unit.read_text() if self.unit.exists() else None
        elif action == "disable":
            self.is_enabled = False
            self.stop()
        else:
            assert self.loaded is not None and args[-1] == UNIT
            self.is_enabled = self.is_enabled or action == "enable"
            self.stop()
            self.start()
        return CommandResult(0, "", "")

    def start(self) -> None:
        """단위가 하는 대로 `current`의 엔진 API를 띄운다."""
        assert self.loaded is not None
        root = UnitValues.parse(self.loaded).root
        side = os.readlink(root / "current")
        mode = self.modes.get(side, "good")
        if mode.isdigit():
            self.last_exit = int(mode)
            return
        self.last_exit = 0
        python = "/usr/bin/python3" if mode == "other python" else str(root / side / "bin" / "python")
        self.main = self.spawn(python, "-m", "roboframework.api")
        if mode != "old token":
            self.token.parent.mkdir(exist_ok=True)
            self.token.unlink(missing_ok=True)
            self.token.write_text(f"token-{self.main}\n")
        lock = self.token.with_name("token.lock")
        self.lock = open(lock, "ab")  # noqa: SIM115
        fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        (self.proc / str(self.main) / "fd" / "4").symlink_to(lock)
        other = self.spawn("/usr/bin/other") if mode == "someone else's port" else 0
        self.listen([("0100007F", other or self.main)] + ([("00000000", self.main)] if mode == "wide" else []))

    def stop(self) -> None:
        if self.main:
            shutil.rmtree(self.proc / str(self.main))
            self.main = 0
            self.token.unlink(missing_ok=True)
            self.listen([])
        if self.lock is not None:
            self.lock.close()
            self.lock = None

    def spawn(self, *command: str, maps: str = "") -> int:
        self.next_pid += 1
        folder = self.proc / str(self.next_pid)
        (folder / "fd").mkdir(parents=True)
        (folder / "cmdline").write_bytes("\0".join(command).encode() + b"\0")
        (folder / "maps").write_text(maps)
        (folder / "fd" / "3").symlink_to(f"socket:[{self.next_pid}]")
        return self.next_pid

    def listen(self, places: list[tuple[str, int]]) -> None:
        rows = [f"  0: {address}:{PORT:04X} 00000000:0000 0A 0:0 0:0 0 1000 0 {pid} 1" for address, pid in places]
        (self.proc / "net" / "tcp").write_text("\n".join(["head", *rows]))

    def health(self, port: int, token: str) -> bool:
        return port == PORT and bool(self.main) and token == f"token-{self.main}"


@pytest.fixture
def machine(tmp_path: Path) -> Machine:
    """아직 깔지 않은 컴퓨터.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """
    return Machine(tmp_path)


def test_install_builds_from_the_commit_and_starts(machine: Machine) -> None:
    """커밋의 파일만으로 환경을 만들고, 단위를 켜고, 주소와 토큰 파일의 경로만 말한다. 키와 토큰은 어디에도 없다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    (machine.repo / "code.py").write_text("고치던 것")
    (machine.repo / "stray.py").write_text("새 파일")
    machine.shell |= {"KIS_APP_SECRET": ""}
    machine.install()
    assert machine.code_of(machine.side()) == "첫 판" and not (machine.root / machine.side() / "stray.py").exists()
    assert machine.running() == machine.side() and machine.is_enabled
    assert f"http://127.0.0.1:{PORT}" in machine.said[-1] and str(machine.token) in machine.said[-1]
    assert machine.root.stat().st_mode & 0o777 == 0o700
    assert list(machine.root.glob("source-*")) == [] and not machine.record.exists()
    written = "".join([*machine.said, machine.unit.read_text(), json.dumps(machine.calls)])
    assert KEY not in written and "token-" not in written
    report = machine.tool().status()
    assert (report["installed"], report["enabled"], report["active"], report["lock_owner"]) == (True, True, "active", "unit")
    assert report["commit"] == machine.git("rev-parse", "HEAD") and report["interrupted_update"] is None
    with pytest.raises(ToolError, match="이미 깔려"):
        machine.install()


def test_the_unit_file_is_what_the_design_says(machine: Machine) -> None:
    """단위의 줄, 지우는 이름, 옮기는 값이 19.2와 같다. 다른 판이 쓴 단위에서도 값을 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#192-단위-파일
    """
    machine.shell |= {"DOCKER_HOST": "unix:///run/50%/docker.sock", "XDG_STATE_HOME": str(machine.folder / "state")}
    values = UnitValues(machine.root, machine.folder / "my %h repo" / ".env", PORT, machine.tool()._unit_environment())
    text = values.text()
    assert UnitValues.parse(text) == values
    assert f'Environment="PATH={machine.bin}:/usr/bin:/bin"' in text and "unix:///run/50%%/docker.sock" in text
    assert "my %%h repo" in text and "EnvironmentFile" not in text
    (unset,) = [line for line in text.splitlines() if line.startswith("UnsetEnvironment=")]
    names = set(unset.removeprefix("UnsetEnvironment=").split())
    assert {"PYTHONPATH", "ROBOFRAMEWORK_TRADING_DIR", "ROBOFRAMEWORK_ENGINE_ENV_FILE", "SUPABASE_URL", "KIS_APP_KEY"} <= names
    assert not names & {"PATH", *engine_service.CARRIED}
    for line in ("Type=exec", "Restart=on-failure", "RestartSec=60s", "KillMode=process", "NoNewPrivileges=yes",
                 "StartLimitIntervalSec=0", "WantedBy=default.target", 'Environment="PYTHONSAFEPATH=1"'):  # fmt: skip
        assert line in text.splitlines()
    for bad in ('a"b', "a$b", "a\\b", "a\nb"):
        with pytest.raises(ToolError, match="쓸 수 없는"):
            UnitValues(machine.root, machine.folder / bad, PORT, ()).text()
    with pytest.raises(ToolError, match="모양이 아니다"):
        UnitValues.parse(text.replace("engine-api run", "engine-api walk"))


@pytest.mark.skipif(shutil.which("systemd-analyze") is None, reason="systemd-analyze가 없다")
def test_systemd_accepts_the_unit_file(machine: Machine) -> None:
    """진짜 systemd의 검사기가 단위 파일을 받아들인다. 깔지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#192-단위-파일
    """
    machine.install()
    python = machine.root / machine.side() / "bin" / "python"
    python.unlink()
    python.symlink_to("/usr/bin/true")
    done = subprocess.run(
        ["systemd-analyze", "--user", "verify", str(machine.unit)], capture_output=True, text=True, check=False, timeout=60
    )
    if "Failed to" in done.stderr and "bus" in done.stderr:
        pytest.skip("사용자 systemd에 닿지 않는다")
    assert (done.returncode, UNIT in done.stderr) == (0, False), done.stderr


def test_dry_run_changes_nothing(machine: Machine) -> None:
    """--dry-run은 단위와 할 일을 보이기만 한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.tool().install(machine.env_file, PORT, machine.repo, dry_run=True)
    assert "NoNewPrivileges=yes" in machine.said[0] and "enable --now" in machine.said[1]
    assert machine.calls == [] and not machine.root.exists() and not machine.unit.exists()


@pytest.mark.parametrize("action", ["install", "update"])
def test_another_engine_api_stops_the_tool(machine: Machine, action: str) -> None:
    """앱이나 사람이 띄운 엔진 API가 잠금을 쥐었으면 아무것도 바꾸지 않고 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    if action == "update":
        machine.install()
        machine.stop()
    machine.token.parent.mkdir(exist_ok=True)
    before, machine.calls = machine.snapshot(), []
    with open(machine.token.with_name("token.lock"), "ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with pytest.raises(ToolError, match="먼저 그것을 끈다") as error:
            getattr(machine, action)()
    assert error.value.code == engine_api.EXIT_RUNNING
    assert machine.snapshot() == before and machine.changes() == [] and not any(call[0] == "uv" for call in machine.calls)


def test_a_used_port_stops_the_install(machine: Machine) -> None:
    """포트를 다른 프로그램이 쓰면 만들기 앞에 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    tool = machine.tool()
    tool._is_port_free = lambda port: False
    with pytest.raises(ToolError) as error:
        tool.install(machine.env_file, PORT, machine.repo)
    assert error.value.code == engine_api.EXIT_PORT_IN_USE and machine.snapshot() == {}


@pytest.mark.parametrize("action", ["install", "update", "uninstall", "recover"])
def test_two_tools_do_not_run_together(machine: Machine, action: str) -> None:
    """다른 도구가 도는 중이면 기다리지 않고 바로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    if action != "install":
        machine.install()
    before, machine.calls = machine.snapshot(), []
    with machine.tool()._locked(), pytest.raises(ToolError, match="도는 중"):
        getattr(machine if action in ("install", "update") else machine.tool(), action)()
    assert machine.snapshot() == before and machine.calls == []


def _shell_risk(machine: Machine) -> None:
    machine.shell["ROBOFRAMEWORK_ACCOUNT"] = "paper"


def _shell_key(machine: Machine) -> None:
    machine.shell["KIS_APP_SECRET"] = KEY


def _manager_unknown(machine: Machine) -> None:
    machine.manager["ROBOFRAMEWORK_BRAND_NEW_DIR"] = KEY


def _shell_secrets(machine: Machine) -> None:
    machine.shell["ROBOFRAMEWORK_SECRETS_FILE"] = str(machine.folder / "other.json")


def _snap(machine: Machine) -> None:
    machine.is_docker_blocked = True


@pytest.mark.parametrize(("spoil", "name"), [
    (_shell_risk, "ROBOFRAMEWORK_ACCOUNT"), (_shell_key, "KIS_APP_SECRET"), (_shell_secrets, "ROBOFRAMEWORK_SECRETS_FILE"),
    (_manager_unknown, "ROBOFRAMEWORK_BRAND_NEW_DIR"), (_snap, "container"),
])  # fmt: skip
@pytest.mark.parametrize("action", ["install", "update"])
def test_a_shell_that_differs_from_the_service_is_refused(
    machine: Machine, spoil: Callable[[Machine], None], name: str, action: str
) -> None:
    """셸과 서비스가 다르게 보면 다른 이름만 말하고 서비스를 바꾸지 않는다. 값은 말하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    if action == "update":
        machine.install()
    spoil(machine)
    unit, link, machine.calls = machine.unit.exists() and machine.unit.read_text(), None, []
    if action == "update":
        link = machine.side()
    with pytest.raises(ToolError, match="결과가 다르다") as error:
        getattr(machine, action)()
    assert name in str(error.value) and KEY not in str(error.value) and "other.json" not in str(error.value)
    assert machine.changes() == [] and (machine.unit.exists() and machine.unit.read_text()) == unit
    assert (machine.side() if action == "update" else None) == link and not machine.record.exists()


def test_a_later_shell_with_another_data_home_is_refused(machine: Machine) -> None:
    """깐 뒤 셸에만 생긴 XDG_DATA_HOME은 키 저장소의 자리를 바꾸므로 업데이트하지 않는다.

    docker가 단위의 PATH에 없는 때도 같다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    machine.shell["XDG_DATA_HOME"] = str(machine.folder / "elsewhere")
    with pytest.raises(ToolError, match="키 저장소"):
        machine.update()
    del machine.shell["XDG_DATA_HOME"]
    moved = machine.folder / "bin2"
    moved.mkdir()
    (machine.bin / "docker").rename(moved / "docker")
    machine.shell["PATH"] = f"{moved}:{machine.shell['PATH']}"
    with pytest.raises(ToolError, match="container"):
        machine.update()
    assert machine.running() == machine.side() == "a"


def test_old_values_the_manager_inherited_do_not_reach_the_service(machine: Machine) -> None:
    """systemd가 물려받은 옛 값 가운데 우리가 아는 이름은 단위가 지우므로 어긋나지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#192-단위-파일
    """
    machine.manager |= {"ROBOFRAMEWORK_TRADING_DIR": "/old", "ROBOFRAMEWORK_SECRETS_FILE": "/old", "KIS_APP_KEY": "old"}
    machine.install()
    assert machine.running() == machine.side()


def test_a_failed_check_stops_before_the_unit(machine: Machine) -> None:
    """확인이 통과하지 못하면 까닭과 종료 코드를 말하고 깔지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.env_file.write_text(f"ROBOFRAMEWORK_TRADING_DIR={machine.folder / 'missing'}\n")
    with pytest.raises(ToolError, match="통과하지 못했다") as error:
        machine.install()
    assert error.value.code == engine_api.EXIT_BAD_SETTINGS and machine.changes() == [] and not machine.unit.exists()
    machine.env_file.write_text("")
    with pytest.raises(ToolError, match="ROBOFRAMEWORK_TRADING_DIR"):
        machine.install()


@pytest.mark.parametrize("words", ["git", "uv", "engine-api unit", "check", "systemctl --user daemon-reload", "enable"])
def test_a_failed_install_leaves_no_unit(machine: Machine, words: str) -> None:
    """까는 도중의 어떤 실패도 단위와 링크를 남기지 않고, 까닭을 고치면 다시 깔 수 있다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.fail[words] = CommandResult(1, "", "boom")
    with pytest.raises(ToolError, match="boom"):
        machine.install()
    assert not machine.unit.exists() and not machine.is_enabled and not (machine.root / "current").is_symlink()
    machine.fail.clear()
    machine.install()
    assert machine.running() == machine.side()


@pytest.mark.parametrize(("mode", "why"), [
    ("2", "종료 코드 2"), ("old token", "토큰 파일"), ("someone else's port", "듣는 것"), ("wide", "다른 주소"),
    ("other python", "그 환경의"),
])  # fmt: skip
def test_a_service_that_is_not_really_up_is_not_called_up(machine: Machine, mode: str, why: str) -> None:
    """남의 엔진 API가 답하거나, 옛 토큰 파일이 남았거나, 다른 주소에도 열리면 떴다고 하지 않는다.

    깔기는 되돌리고 업데이트는 앞의 것으로 간다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.token.parent.mkdir()
    machine.token.write_text("old")
    machine.modes["a"] = mode
    with pytest.raises(ToolError, match=why):
        machine.install()
    assert not machine.unit.exists() and machine.main == 0
    machine.modes.clear()
    machine.install()
    machine.commit("둘째 판")
    machine.modes["b"] = mode
    with pytest.raises(ToolError, match="앞의 것이 돈다"):
        machine.update()
    assert machine.running() == machine.side() == "a" and not machine.record.exists()


def test_a_service_that_dies_soon_is_not_up(machine: Machine) -> None:
    """떴다가 10초 안에 죽으면 떴다고 하지 않는다. 되살아나 번호가 바뀐 것도 같다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    def die() -> None:
        if machine.main:
            machine.stop()
            machine.start()

    machine.on_sleep = die
    with pytest.raises(ToolError, match="다른 프로세스로 바뀌었다"):
        machine.install()
    assert not machine.unit.exists()


def test_a_restart_that_did_nothing_is_not_an_update(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """restart가 성공이라고 했는데 앞의 프로세스가 그대로면, 토큰 파일이 바뀌었어도 업데이트했다고 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    real, python = machine.systemctl, machine.proc / str(machine.main) / "cmdline"

    def lazy(action: str, *args: str) -> CommandResult:
        if action != "restart":
            return real(action, *args)
        python.write_bytes(python.read_bytes().replace(b"/a/bin", b"/b/bin"))
        os.utime(machine.token, ns=(1, 1))
        return CommandResult(0, "", "")

    monkeypatch.setattr(machine, "systemctl", lazy)
    with pytest.raises(ToolError, match="새로 뜨지 않았다"):
        machine.update()
    assert machine.side() == "a" and machine.record.exists()


def test_an_update_switches_once_and_keeps_the_old_side(machine: Machine) -> None:
    """업데이트는 쉬는 쪽에 만들어 한 번의 restart로 바꾼다. 앞의 쪽은 남고, 없는 커밋이면 돌던 것이 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    second = machine.commit("둘째 판")
    machine.commit("셋째 판")
    unit, machine.calls = machine.unit.read_text(), []
    machine.update(second)
    assert (machine.side(), machine.running()) == ("b", "b") and (machine.code_of("a"), machine.code_of("b")) == ("첫 판", "둘째 판")
    assert machine.changes() == ["restart"] and machine.unit.read_text() == unit and not machine.record.exists()
    pid = machine.main
    with pytest.raises(ToolError, match="찾지 못했다"):
        machine.update("--output=x")
    assert machine.main == pid and machine.code_of("a") == "첫 판"
    machine.update()
    assert (machine.side(), machine.code_of("a")) == ("a", "셋째 판")
    machine.stop()
    machine.update()  # 돌던 것이 없어도 한다
    assert machine.running() == "b"


@pytest.mark.parametrize("path", ["a/bin/python", "current/bin/python", "a/lib/x.so"])
def test_running_children_are_left_alone(machine: Machine, path: str) -> None:
    """쉬는 쪽을 쓰거나 current로 뜬 정리 자식이 있으면 바꾸지 않고, 그것을 끄지도 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    machine.update()
    assert machine.side() == "b"
    used = machine.root / path
    child = (
        machine.spawn("/usr/bin/python3", maps=f"7f-80 r-xp 0 08:01 5 {used}\n")
        if path.endswith(".so")
        else machine.spawn(str(used), "-m", "roboframework.services", "docker-cleanup", "run")
    )
    machine.calls, pid = [], machine.main
    with pytest.raises(ToolError, match=str(child)):
        machine.update()
    assert (machine.proc / str(child)).exists() and machine.main == pid and machine.side() == "b" and machine.changes() == []
    with pytest.raises(ToolError, match=str(child)):
        machine.tool().uninstall()
    assert machine.main == pid and machine.unit.exists()
    shutil.rmtree(machine.proc / str(child))
    machine.update()
    assert machine.side() == "a"


def test_a_new_unit_shape_comes_and_goes_with_the_update(machine: Machine) -> None:
    """새 판이 단위의 모양을 바꾸면 함께 바꾸고, 뜨지 않으면 링크와 단위가 함께 돌아간다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    before = machine.unit.read_text()
    machine.unit_extra, machine.modes["b"] = "PrivateTmp=no\n", "2"
    machine.calls = []
    with pytest.raises(ToolError, match="앞의 것이 돈다"):
        machine.update()
    assert any("--property=PrivateTmp=no" in call for call in machine.calls)
    assert machine.unit.read_text() == before == machine.loaded and machine.running() == "a"
    assert not (machine.root / "unit.previous").exists()
    machine.modes.clear()
    machine.update()
    assert "PrivateTmp=no" in machine.unit.read_text() and machine.unit.read_text() == machine.loaded and machine.running() == "b"


def test_when_neither_side_starts_the_way_out_is_open(machine: Machine) -> None:
    """앞의 것도 뜨지 않으면 크게 알리고 기록을 남긴다. --recover는 제자리로 돌린 뒤 기록을 지워 다음 업데이트를 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    before = machine.unit.read_text()
    machine.unit_extra = "PrivateTmp=no\n"
    machine.modes = {"a": "2", "b": "2"}
    with pytest.raises(ToolError) as error:
        machine.update()
    assert all(word in str(error.value) for word in ("뜨지 않는다!", "/halt", "journalctl", "--recover"))
    assert machine.side() == "a" and machine.record.exists() and machine.unit.read_text() == before
    assert machine.tool().status()["interrupted_update"]["to"] == "b"
    with pytest.raises(ToolError, match="--recover"):
        machine.update()
    with pytest.raises(ToolError, match="되돌리기는 끝났고") as error:
        machine.tool().recover()
    assert engine_service.MEANINGS[2] in str(error.value) and not machine.record.exists()
    assert machine.side() == "a" and machine.unit.read_text() == before
    machine.modes = {"a": "2"}
    machine.update()
    assert machine.running() == "b"
    machine.tool().recover()
    assert machine.said[-1] == "끊긴 업데이트가 없다."


@pytest.mark.parametrize("text", [engine_service.RESTART_TEXT, engine_service.BACK_TEXT])
def test_the_gap_is_told_right_before_each_restart(machine: Machine, text: str) -> None:
    """다시 띄우기 바로 앞과 되돌리기 앞에, 긴급 정지가 닿지 않는 동안과 텔레그램 /halt를 말한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    machine.modes["b"], tool, at = "2", machine.tool(), []
    tool._say = lambda said: at.append(len(machine.changes())) if said == text else None
    with pytest.raises(ToolError):
        tool.update(machine.repo)
    assert [machine.changes()[index] for index in at] == ["restart"]
    assert all(word in text for word in ("긴급 정지가 닿지 않는다", "몇 초", "1~2분", "/halt"))
    assert ("앞의 판도 뜨지 않으면" in text) is (text == engine_service.BACK_TEXT) is not ("새 판이 뜨지 않으면" in text)


@pytest.mark.parametrize("broken", ["systemd", "disk at the record", "disk at the unit", "disk at the link"])
def test_a_failure_before_the_restart_keeps_the_running_engine(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    """다시 띄우기 앞에 디스크가 차거나 daemon-reload가 실패하면 도는 것을 끄지 않고, 뜨지 않는다고도 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    before, pid, machine.unit_extra = machine.unit.read_text(), machine.main, "PrivateTmp=no\n"
    machine.calls = []
    full = {"record": machine.record, "unit": machine.unit, "link": machine.root / "current"}.get(broken.split()[-1])
    real = os.replace

    def replace(source: Any, target: Any) -> None:
        if Path(target) == full:
            raise OSError(28, "No space left on device")
        real(source, target)

    with monkeypatch.context() as patch:
        patch.setattr(os, "replace", replace)
        if full is None:
            machine.fail["daemon-reload"] = CommandResult(1, "", "no bus")
        with pytest.raises(ToolError) as error:
            machine.update()
        text = str(error.value)
        assert "뜨지 않는다" not in text and "disable" not in text and "restart" not in machine.changes()
        assert machine.main == pid and machine.side() == "a" and machine.unit.read_text() == before
        if full is None:
            assert "지금 돌고 있고 앱의 긴급 정지도 된다" in text and "--recover" in text and machine.record.exists()
            with pytest.raises(ToolError, match="지금 돌고 있고"):
                machine.tool().recover()
            assert machine.main == pid and machine.record.exists()
        else:
            assert not machine.record.exists() and ("바꾼 것은 없다" in text) is (broken == "disk at the record")
    machine.fail.clear()
    machine.tool().recover()
    assert machine.main == pid and not machine.record.exists() and "restart" not in machine.changes()
    machine.update()
    assert machine.running() == "b"


def test_an_unfinished_way_back_does_not_call_a_running_engine_dead(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """새 판이 도는데 systemd가 답하지 않아 되돌리지도 못하면, 돌고 있다고 말하고 --recover를 하라고 한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    real = machine.systemctl

    def silent(action: str, *args: str) -> CommandResult:
        done = real(action, *args)
        if action == "restart":
            machine.fail["systemctl"] = CommandResult(1, "", "no bus")
        return done

    monkeypatch.setattr(machine, "systemctl", silent)
    with pytest.raises(ToolError, match="지금 돌고 있고") as error:
        machine.update()
    assert "뜨지 않는다" not in str(error.value) and machine.running() == "b" and machine.record.exists()
    with pytest.raises(ToolError, match="지금 돌고 있고"):
        machine.tool().recover()


def test_a_running_engine_that_does_not_answer_is_not_called_dead(machine: Machine) -> None:
    """.env의 계좌 폴더를 바꿔 토큰의 자리가 달라져도, 우리 쪽이 포트를 듣고 있으면 돌지만 확인하지 못했다고 말한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    moved = machine.folder / "moved"
    moved.mkdir()
    machine.env_file.write_text(f"ROBOFRAMEWORK_TRADING_DIR={moved}\nKIS_APP_KEY={KEY}\n")
    machine.unit_extra, pid = "PrivateTmp=no\n", machine.main
    machine.fail["daemon-reload"] = CommandResult(1, "", "no bus")
    for action in (machine.update, machine.tool().recover):
        with pytest.raises(ToolError, match="답을 확인하지 못했다") as error:
            action()
        text = str(error.value)
        assert "/halt" in text and "--recover" in text and "뜨지 않는다" not in text and "disable" not in text
        assert machine.main == pid and machine.record.exists()
    machine.on_sleep = lambda: machine.stop() if machine.main else None
    with pytest.raises(ToolError, match="뜨지 않는다"):  # 보는 사이에 꺼졌다
        machine.tool().recover()


def test_a_port_someone_else_hears_is_not_our_engine(machine: Machine) -> None:
    """우리 쪽의 프로세스가 있어도 포트를 남이 들으면 도는 것으로 치지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    machine.unit_extra = "PrivateTmp=no\n"
    machine.fail["daemon-reload"] = CommandResult(1, "", "no bus")
    machine.listen([("0100007F", 1)])  # 포트를 남이 들으면 우리 것이 도는 것이 아니다
    with pytest.raises(ToolError, match="뜨지 않는다"):
        machine.update()


def test_a_restart_that_is_refused_ends_the_way_back(machine: Machine) -> None:
    """앞의 판을 다시 띄우라고 했는데 그 명령이 실패하면 띄워 본 것이다. 기록을 지워 다음 업데이트를 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    machine.modes = {"a": "2", "b": "2"}
    with pytest.raises(ToolError):
        machine.update()
    machine.fail["restart"] = CommandResult(1, "", "Failed to execute")
    with pytest.raises(ToolError, match="되돌리기는 끝났고"):
        machine.tool().recover()
    assert not machine.record.exists()


def test_a_dead_engine_and_a_deaf_systemd_keep_the_record(machine: Machine) -> None:
    """엔진이 죽어 있고 daemon-reload도 실패한 --recover는 띄워 보지 못했으므로 기록을 남기고, 다시 하면 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    machine.unit_extra = "PrivateTmp=no\n"
    machine.fail["daemon-reload"] = CommandResult(1, "", "no bus")
    with pytest.raises(ToolError):
        machine.update()
    machine.stop()
    for _ in range(2):
        with pytest.raises(ToolError, match="되돌리지 못했다") as error:
            machine.tool().recover()
        assert machine.record.exists() and "--recover" in str(error.value) and "/halt" in str(error.value)
    machine.fail.clear()
    machine.tool().recover()
    assert machine.running() == "a" and not machine.record.exists()


def test_a_way_back_after_an_asked_restart_starts_the_old_side_again(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """다시 띄우라고 한 뒤에는 앞의 것이 아직 돌아도 다시 띄운다. 곧 꺼질 것일 수 있다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    real, pid, asked = machine.systemctl, machine.main, []

    def ignored_once(action: str, *args: str) -> CommandResult:
        if action == "restart" and not asked:
            asked.append(action)
            return CommandResult(0, "", "")
        return real(action, *args)

    monkeypatch.setattr(machine, "systemctl", ignored_once)
    with pytest.raises(ToolError, match="앞의 것이 돈다"):
        machine.update()
    assert machine.changes()[-2:] == ["restart", "restart"] and machine.main != pid and machine.running() == "a"


def _counting(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """파일을 놓고 지우는 자리도 센다."""
    for owner, name in ((os, "replace"), (Path, "unlink")):
        real = getattr(owner, name)

        def counted(*args: Any, real: Callable[..., Any] = real, **named: Any) -> Any:
            if str(args[0]).startswith((str(machine.root), str(machine.unit.parent))):
                machine.step()
            return real(*args, **named)

        monkeypatch.setattr(owner, name, counted)


def _until_done(machine: Machine, at: int, action: Callable[[], None]) -> bool:
    """at번째 자리에서 죽인다. 끝까지 갔으면 참이다."""
    machine.steps, machine.kill_at = 0, at
    try:
        action()
    except Killed:
        return False
    except ToolError:
        pass
    finally:
        machine.kill_at = -1
    return True


@pytest.mark.parametrize("mode", ["good", "2"])
@pytest.mark.parametrize("extra", ["", "PrivateTmp=no\n"])
def test_an_update_killed_anywhere_can_be_finished(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, extra: str) -> None:
    """어느 자리에서 죽어도 current는 온전한 환경을 가리키고, 끊긴 것을 status가 말하며, --recover나 다시 하는 update가 끝낸다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    interrupted, at, is_done = 0, 0, False
    while not is_done:
        at += 1
        (tmp_path / str(at)).mkdir()
        machine = Machine(tmp_path / str(at))
        machine.install()
        before = machine.unit.read_text()
        machine.commit("둘째 판")
        machine.unit_extra, machine.modes["b"] = extra, mode
        with monkeypatch.context() as patch:
            _counting(machine, patch)
            is_done = _until_done(machine, at, machine.update)
        assert (machine.root / "current" / "bin" / "python").exists() and machine.unit.exists()
        assert machine.main or machine.last_exit  # 꺼진 채 남지 않는다. 뜨지 않으면 systemd가 되풀이한다.
        report = machine.tool().status()
        assert (report["interrupted_update"] is not None) is machine.record.exists()
        if machine.record.exists():
            interrupted += 1
            with pytest.raises(ToolError, match="--recover"):
                machine.update()
            machine.tool().recover()
        assert not machine.record.exists() and machine.running() == machine.side()
        assert machine.unit.read_text() == machine.loaded or not extra
        if machine.side() == "a":
            assert machine.unit.read_text() == before
        machine.modes.clear()
        side = machine.side()
        machine.update()
        assert machine.running() == machine.side() != side and machine.code_of(machine.side()) == "둘째 판"
        machine.stop()
    assert at > 20 and interrupted >= 5


def test_a_recovery_killed_anywhere_can_be_done_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """--recover가 도중에 죽어도 다시 하면 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    at, is_done = 0, False
    while not is_done:
        at += 1
        (tmp_path / str(at)).mkdir()
        machine = Machine(tmp_path / str(at))
        machine.install()
        before = machine.unit.read_text()
        machine.unit_extra, machine.modes = "PrivateTmp=no\n", {"a": "2", "b": "2"}
        with pytest.raises(ToolError):
            machine.update()
        machine.modes.clear()
        with monkeypatch.context() as patch:
            _counting(machine, patch)
            is_done = _until_done(machine, at, machine.tool().recover)
        assert (machine.root / "current" / "bin" / "python").exists()
        machine.tool().recover()
        assert machine.running() == machine.side() == "a" and not machine.record.exists() and machine.unit.read_text() == before
        machine.stop()
    assert at > 5


def test_an_install_killed_anywhere_can_be_done_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """깔다가 죽으면 다시 깔거나, 단위가 이미 있으면 지우고 다시 깐다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    at, is_done = 0, False
    while not is_done:
        at += 1
        (tmp_path / str(at)).mkdir()
        machine = Machine(tmp_path / str(at))
        with monkeypatch.context() as patch:
            _counting(machine, patch)
            is_done = _until_done(machine, at, machine.install)
        if machine.unit.exists():
            machine.tool().uninstall()
            assert not machine.unit.exists() and not machine.root.exists() and machine.main == 0
        machine.install()
        assert machine.running() == machine.side()
        machine.stop()
    assert at > 10


def test_a_broken_record_does_not_guess(machine: Machine) -> None:
    """기록이 망가졌으면 짐작하지 않고 지우고 다시 깔라고 한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    for text in ("[", '{"from": "a", "to": "a", "unit_changed": true}', '{"from": "../x", "to": "b", "unit_changed": false}'):
        machine.record.write_text(text)
        assert machine.tool().status()["interrupted_update"] is not None
        machine.calls = []
        with pytest.raises(ToolError, match="망가졌다"):
            machine.tool().recover()
        assert machine.changes() == [] and machine.running() == "a"
    machine.tool().uninstall()
    assert not machine.root.exists()


def test_uninstall_removes_only_its_own(machine: Machine) -> None:
    """이 단위와 엔진 폴더만 지운다. 정리의 예약이 이 파이썬을 쓰면 지우지 않고 할 일을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.tool().uninstall()
    assert machine.said == ["깔려 있지 않다."] and not machine.root.exists()
    machine.install()
    timer = CleanupPaths.from_env(machine.shell).service_file
    timer.write_text(f'ExecStart="{machine.root}/current/bin/python" -m roboframework.services docker-cleanup run\n')
    with pytest.raises(ToolError, match="docker-cleanup disable"):
        machine.tool().uninstall()
    assert machine.main and machine.unit.exists()
    timer.write_text('ExecStart="/repo/.venv/bin/python" -m x\n')
    mine = machine.root / "mine.txt"
    mine.write_text("내 것")
    neighbour = machine.root.parent / "secrets.json"
    neighbour.write_text("{}")
    machine.tool().uninstall()
    assert not machine.unit.exists() and machine.main == 0 and timer.exists() and neighbour.exists() and machine.env_file.exists()
    assert [path.name for path in machine.root.iterdir()] == ["mine.txt"]


@pytest.mark.parametrize("is_dry", [False, True])
def test_a_folder_that_is_not_ours_is_not_touched(machine: Machine, is_dry: bool) -> None:
    """엔진 폴더에 이 도구의 표 없이 다른 것이 있으면 아무것도 지우지 않고 멈춘다. 빈 폴더에는 깐다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    (machine.root / "a").mkdir(parents=True)
    mine = machine.root / "a" / "mine.txt"
    mine.write_text("내 것")
    machine.root.chmod(0o755)
    with pytest.raises(ToolError, match="만들지 않은 것"):
        machine.tool().install(machine.env_file, PORT, machine.repo, dry_run=is_dry)
    assert mine.read_text() == "내 것" and [path.name for path in machine.root.iterdir()] == ["a"]
    assert machine.root.stat().st_mode & 0o777 == 0o755 and machine.calls == [] and not machine.unit.exists()
    shutil.rmtree(machine.root / "a")
    machine.install()
    assert machine.running() == machine.side()


@pytest.mark.parametrize("odd", ["link", "name", "no mark"])
def test_uninstall_looks_at_the_folder_before_it_stops_anything(machine: Machine, odd: str) -> None:
    """단위의 폴더가 실제 자리와 다르거나, 이름이 틀리거나, 표가 없으면 끄기 앞에 멈추고 끄는 명령을 말한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.install()
    pid, machine.calls = machine.main, []
    if odd == "link":
        real = machine.root.parent.with_name("elsewhere")
        machine.root.parent.rename(real)
        machine.root.parent.symlink_to(real)
    elif odd == "name":
        machine.root.rename(machine.root.with_name("other"))
        machine.unit.write_text(machine.unit.read_text().replace("roboframework/engine", "roboframework/other"))
    else:
        (machine.root / engine_service.MARK_NAME).unlink()
    with pytest.raises(ToolError) as error:
        machine.tool().uninstall()
    text = str(error.value)
    assert f"disable --now {UNIT}" in text and {"link": "링크 너머", "name": "이름", "no mark": "만들지 않은"}[odd] in text
    assert machine.main == pid and machine.unit.exists() and machine.calls == []


def test_uncommitted_files_are_counted(machine: Machine) -> None:
    """커밋되지 않은 고침과 새 파일이 몇 개 빠지는지 말한다. 없으면 말하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    (machine.repo / ".gitignore").write_text(".env\n")
    machine.git("add", ".gitignore")
    machine.commit("둘째 판")
    machine.install()
    assert not any("커밋되지 않은" in said for said in machine.said)
    (machine.repo / "code.py").write_text("고치던 것")
    (machine.repo / "new").mkdir()
    for name in ("one.py", "two.py"):
        (machine.repo / "new" / name).write_text("")
    machine.update()
    assert any("커밋되지 않은 파일 3개" in said for said in machine.said)


@pytest.mark.parametrize(("port", "is_taken"), [(0, False), (1023, False), (1024, True), (65535, True), (65536, False)])
def test_only_ordinary_ports_are_taken(machine: Machine, port: int, is_taken: bool) -> None:
    """포트는 1024~65535만 받는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    if is_taken:
        machine.tool().install(machine.env_file, port, machine.repo, dry_run=True)
        assert f"--port {port} " in machine.said[0]
        return
    with pytest.raises(ToolError, match="1024~65535") as error:
        machine.tool().install(machine.env_file, port, machine.repo, dry_run=True)
    assert error.value.code == engine_api.EXIT_BAD_SETTINGS and machine.said == []


def test_an_install_that_cannot_be_turned_off_says_how(machine: Machine) -> None:
    """되돌리다 disable까지 실패하면 단위를 남기고 끄는 명령을 말한다. 그 뒤에 uninstall로 지운다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    machine.modes["a"] = "other python"
    machine.fail["disable"] = CommandResult(1, "", "no bus")
    with pytest.raises(ToolError, match="아직 켜져 있을 수") as error:
        machine.install()
    assert f"systemctl --user disable --now {UNIT}" in str(error.value) and "깔기 전처럼 없다" not in str(error.value)
    assert machine.unit.exists() and (machine.root / "current").is_symlink()
    machine.fail.clear()
    machine.tool().uninstall()
    assert machine.main == 0 and not machine.unit.exists() and not machine.root.exists()


def test_status_says_who_runs_and_never_reads_the_token(machine: Machine, monkeypatch: pytest.MonkeyPatch) -> None:
    """남이 띄운 것, 뜨지 않은 까닭, 끊긴 업데이트를 말한다. systemd에 닿지 않아도 답한다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    monkeypatch.setattr(engine_service.sys, "platform", "linux")
    assert machine.tool().status()["installed"] is False
    machine.install()
    machine.stop()
    machine.last_exit = 5
    machine.token.write_text("token-old")
    machine.token.chmod(0)
    with open(machine.token.with_name("token.lock"), "ab") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        out = io.StringIO()
        make = lambda environ, say: _with_say(machine, say)  # noqa: E731
        assert run_cli("status", environ=machine.shell, make=make, out=out) == 0
    text = out.getvalue()
    assert engine_service.MEANINGS[5] in text and "다른 엔진 API" in text and "token-old" not in text
    machine.fail["systemctl"] = CommandResult(1, "", "no bus")
    out = io.StringIO()
    assert run_cli("status", environ=machine.shell, as_json=True, make=make, out=out) == 0
    assert "no bus" in json.loads(out.getvalue())["problem"]


def _with_say(machine: Machine, say: Callable[[str], None]) -> EngineTool:
    tool = machine.tool()
    tool._say = say
    return tool


def test_the_command_line_passes_what_it_reads(
    machine: Machine, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """engine-api의 새 명령이 도구에 닿고, 실패는 한 줄과 종료 코드로 끝난다. Linux가 아니면 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    monkeypatch.chdir(machine.repo)
    monkeypatch.setattr(engine_service.sys, "platform", "linux")
    monkeypatch.setattr(engine_service, "run_command", machine)
    assert cli.main(["engine-api", "status"], environ=machine.shell) == 0
    assert "깔려 있지 않다" in capsys.readouterr().out
    assert cli.main(["engine-api", "install", "--dry-run", "--port", str(PORT)], environ=machine.shell) == 0
    out = capsys.readouterr().out
    assert f'--env-file "{machine.env_file}" --port {PORT}' in out and not machine.root.exists()
    for wrong in (["update"], ["update", "--recover"], ["unit"]):
        assert cli.main(["engine-api", *wrong], environ=machine.shell) != 0
        assert capsys.readouterr().err.startswith("error: ")
    monkeypatch.chdir(machine.folder)
    assert cli.main(["engine-api", "install"], environ=machine.shell) == 2
    monkeypatch.setattr(engine_service.sys, "platform", "darwin")
    assert cli.main(["engine-api", "status"], environ=machine.shell) == 1


def test_a_cleanup_schedule_uses_the_steady_link(machine: Machine) -> None:
    """엔진 API가 켠 Docker 정리의 예약은 current를 거친 파이썬을 적는다. 저장소의 파이썬은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#193-명령-업데이트-로그-끄기
    """
    python = machine.root / "a" / "bin" / "python"
    assert steady_python(str(python)) == str(python)  # 아직 current가 없다
    machine.install()
    done = CommandResult(0, "", "")
    code = docker_cleanup.run_cli(
        "enable", as_json=True, environ=machine.shell, runner=lambda *given, **more: done, python=str(python),
        working_dir=machine.root, platform="linux", out=io.StringIO(),
    )  # fmt: skip
    text = CleanupPaths.from_env(machine.shell).service_file.read_text()
    assert code == 0 and f'ExecStart="{machine.root}/current/bin/python"' in text and "/a/bin" not in text
    for other in ("/repo/.venv/bin/python", "/x/engine/a/bin/python", "python"):
        assert steady_python(other) == other
