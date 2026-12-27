"""따로 둔 환경(Deploy.md 19.3)을 진짜로 만들어 임시 폴더와 빈 포트에 엔진 API를 띄워 본다. systemd에는 깔지 않는다.

`ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다. docker가 없는 PATH로 띄워 도는 매매 컨테이너와 견주지 않는다.
패키지는 이 컴퓨터의 uv 보관함에서 먼저 찾고, 없을 때만 받는다.

@doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from roboframework.services.docker_cleanup import CommandResult
from roboframework.services.engine_service import EngineTool, UnitValues, run_command

REPO = Path(__file__).resolve().parents[2]
READS = (
    "/v1/account", "/v1/agents/cards", "/v1/agents/scoreboard", "/v1/agents/status", "/v1/auth/session", "/v1/auto-trading",
    "/v1/docker-cleanup", "/v1/engine-check", "/v1/fill-compare/day", "/v1/fill-compare/month", "/v1/health", "/v1/history",
    "/v1/keys", "/v1/models/attempts", "/v1/models/candidates", "/v1/models/current", "/v1/orders", "/v1/safety",
    "/v1/targets/latest",
)  # fmt: skip


class Engine:
    """따로 둔 환경 하나와 지어낸 계좌 폴더.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """

    def __init__(self, folder: Path) -> None:
        self.home, self.repo = folder / "home", folder / "repo"
        for path in (self.home, self.repo, *(folder / name for name in ("trading", "risk", "journal", "targets", "agents", "data"))):
            path.mkdir()
        self.halt = folder / "risk" / "HALT"
        (folder / "risk" / "risk.toml").write_text('halt_file = "HALT"\n')
        self.env_file = self.repo / ".env"
        self.env_file.write_text(
            f"ROBOFRAMEWORK_TRADING_DIR={folder / 'trading'}\nROBOFRAMEWORK_RISK_DIR={folder / 'risk'}\n"
            f"ROBOFRAMEWORK_TARGETS_DIR={folder / 'targets'}\nROBOFRAMEWORK_JOURNAL_DIR={folder / 'journal'}\n"
            f"ROBOFRAMEWORK_AGENTS_DIR={folder / 'agents'}\nROBOFRAMEWORK_DATA_DIR={folder / 'data'}\n"
        )
        self.token_file = folder / "trading" / "api" / "token"
        self.port = _free_port()
        # docker가 없는 PATH. 매매 컨테이너를 보지도 만지지도 않는다.
        (folder / "bin").mkdir()
        (folder / "bin" / "env").symlink_to("/usr/bin/env")
        self.environ = {
            "HOME": str(self.home), "PATH": str(folder / "bin"), "PYTHONSAFEPATH": "1",
            "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(folder / "secrets.key"), "ROBOFRAMEWORK_SECRETS_FILE": str(folder / "secrets.json"),
        }  # fmt: skip
        self.tool = EngineTool(self.environ)
        self.root = self.work_folder = self.tool.places.root

    def start(self, python: Path | None = None) -> subprocess.Popen[str]:
        """단위의 명령 그대로, 작업 폴더도 엔진 폴더로 띄운다."""
        command = [
            str(python or self.root / "current" / "bin" / "python"), "-m", "roboframework.services", "engine-api", "run",
            "--env-file", str(self.env_file), "--port", str(self.port), "--json",
        ]  # fmt: skip
        return subprocess.Popen(
            command, cwd=self.work_folder, env=self.environ, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )

    def ask(self, path: str, *, body: dict | None = None) -> tuple[int, str]:
        """그때의 토큰으로 부른다."""
        request = urllib.request.Request(  # 주소는 늘 127.0.0.1이다
            f"http://127.0.0.1:{self.port}{path}", method="GET" if body is None else "POST",
            data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.token_file.read_text().strip()}", "Content-Type": "application/json"},
        )  # fmt: skip
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(request, timeout=60) as answer:
                return answer.status, answer.read().decode()
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode()

    def wait_up(self, process: subprocess.Popen[str]) -> None:
        """답할 때까지 기다린다."""
        end = time.monotonic() + 60
        while time.monotonic() < end:
            assert process.poll() is None, process.communicate()[0]
            try:
                if self.ask("/v1/health")[0] == 200:
                    return
            except OSError:
                time.sleep(0.1)
        raise AssertionError("the engine api did not answer")


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _run(command: list[str], *, cwd: Path) -> None:
    subprocess.run(command, cwd=cwd, check=True, capture_output=True, timeout=300)


@pytest.fixture(scope="module")
def engine(tmp_path_factory: pytest.TempPathFactory) -> Engine:
    """지금 작업 트리의 코드를 새 저장소에 커밋해, 도구가 하는 그대로 따로 둔 환경을 만든다.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """
    folder = tmp_path_factory.mktemp("engine")
    made = Engine(folder)
    _run(["git", "archive", "--format=tar", f"--output={folder / 'tree.tar'}", "HEAD"], cwd=REPO)
    with tarfile.open(folder / "tree.tar") as files:
        files.extractall(made.repo, filter="data")
    shutil.copytree(REPO / "src" / "roboframework", made.repo / "src" / "roboframework", dirs_exist_ok=True)
    _run(["git", "init", "-q"], cwd=made.repo)
    _run(["git", "add", "src", "rust", "pyproject.toml", "uv.lock", ".python-version"], cwd=made.repo)
    who = ["-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false"]
    _run(["git", *who, "commit", "-q", "-m", "x"], cwd=made.repo)
    # 저장소를 작업 폴더로 띄우면 자식이 이 파일을 우리 모듈로 가져와 읽기 경로가 실패한다.
    (made.repo / "roboframework.py").write_text("raise RuntimeError('the module of the working folder was used')\n")

    def run(args: list[str], **options: object) -> CommandResult:
        if args[0] != "uv":
            return run_command(args, **options)  # type: ignore[arg-type]
        environ = {**os.environ, "UV_PROJECT_ENVIRONMENT": str(made.root / "a")}
        environ.pop("VIRTUAL_ENV", None)
        done = run_command([*args, "--offline"], cwd=options["cwd"], env=environ, timeout=600)  # type: ignore[arg-type]
        return done if done.returncode == 0 else run_command(args, cwd=options["cwd"], env=environ, timeout=600)  # type: ignore[arg-type]

    made.tool._run = run  # type: ignore[assignment]
    with made.tool._locked():
        made.tool._build("a", made.repo, "HEAD")
        made.tool._point_to("a")
    return made


@pytest.fixture
def started(engine: Engine) -> Iterator[Callable[..., subprocess.Popen[str]]]:
    """띄운 것은 이 시험이 끈다.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """
    processes: list[subprocess.Popen[str]] = []

    def start(python: Path | None = None) -> subprocess.Popen[str]:
        processes.append(engine.start(python))
        return processes[-1]

    yield start
    for process in processes:
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=30)


def test_the_separate_environment_runs_the_whole_api(engine: Engine, started: Callable[..., subprocess.Popen[str]]) -> None:
    """api 묶음만으로, 작업 폴더가 엔진 폴더인 채 모든 읽기 경로와 자식이 돈다. 도구도 진짜 /proc에서 떴다고 본다.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """
    process = started()
    engine.wait_up(process)
    failed = {path: answer for path in READS if (answer := engine.ask(path))[0] >= 500}
    assert failed == {}, json.dumps(failed)
    code, text = engine.ask("/v1/engine-check")
    # 자식(engine-api check)이 정말 돌았다. 매매 컨테이너를 보지 않으므로 답은 모름이다.
    answer = json.loads(text)
    assert code == 200 and answer["status"] == "unknown" and answer["container"] == "no_docker", text
    values = UnitValues(engine.root, engine.env_file, engine.port, ())
    shown = {"ActiveState": "active", "MainPID": str(process.pid)}
    engine.tool._show = lambda: shown  # type: ignore[method-assign]
    assert engine.tool._look("a", values, 0, None) == (process.pid, "")
    assert engine.tool._look("b", values, 0, None)[0] == 0
    assert engine.tool._lock_owner(engine.token_file, process.pid) == "unit"
    assert engine.tool._lock_owner(engine.token_file, os.getpid()) == "other"
    assert process.pid in engine.tool._users(engine.root / "a") and engine.tool._users(engine.root / "b") == []


def test_the_repository_as_working_folder_would_break_children(
    engine: Engine, started: Callable[..., subprocess.Popen[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """위의 시험이 작업 폴더를 정말 보는지: 저장소에서 띄우면 같은 파일이 자식의 모듈을 가린다.

    @doc: knowledge/semantic/design/Deploy.md#192-단위-파일
    """
    monkeypatch.setattr(engine, "work_folder", engine.repo)
    engine.wait_up(started())
    assert engine.ask("/v1/models/current")[0] == 500


def test_only_one_runs_on_the_loopback_with_a_fresh_token(engine: Engine, started: Callable[..., subprocess.Popen[str]]) -> None:
    """토큰은 600이고 켤 때마다 바뀐다. 둘째는 3으로 끝난다. 밖의 주소로는 닿지 않고, SIGTERM 뒤 토큰 파일이 없다.

    @doc: knowledge/semantic/design/Deploy.md#196-만드는-차례와-시험
    """
    tokens = []
    for _ in range(2):
        process = started()
        engine.wait_up(process)
        assert engine.token_file.stat().st_mode & 0o777 == 0o600
        tokens.append(engine.token_file.read_text())
        second = started()
        output = second.communicate(timeout=60)[0]
        assert second.returncode == 3 and json.loads(output.splitlines()[-1])["state"] == "running"
        assert engine.token_file.read_text() == tokens[-1]
        with socket.socket() as probe:
            probe.settimeout(3)
            assert probe.connect_ex(("127.0.0.2", engine.port)) != 0
        if (address := _own_address()) is not None:
            with socket.socket() as probe:
                probe.settimeout(3)
                assert probe.connect_ex((address, engine.port)) != 0
        process.terminate()
        log = process.communicate(timeout=30)[0]
        assert not engine.token_file.exists() and tokens[-1].strip() not in log
    assert tokens[0] != tokens[1]


def _own_address() -> str | None:
    """이 컴퓨터의 밖 주소. 보내지 않고 길만 정해 본다. 네트워크가 없으면 None이다."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect(("192.0.2.1", 9))
        except OSError:
            return None
        return probe.getsockname()[0]


def test_the_halt_file_has_the_same_mode_as_from_the_repository(
    engine: Engine, started: Callable[..., subprocess.Popen[str]]
) -> None:
    """화면의 긴급 정지가 만드는 파일의 권한과 주인이 저장소의 파이썬으로 띄운 때와 같다.

    @doc: knowledge/semantic/design/Deploy.md#192-단위-파일
    """
    modes = []
    for python in (None, Path(sys.executable)):
        process = started(python)
        engine.wait_up(process)
        code, text = engine.ask("/v1/safety/stop", body={"reason": "시험"})
        assert code == 200, text
        found = engine.halt.stat()
        modes.append((found.st_mode, found.st_uid, found.st_gid))
        engine.halt.unlink()
        process.terminate()
        process.communicate(timeout=30)
    assert modes[0] == modes[1]
