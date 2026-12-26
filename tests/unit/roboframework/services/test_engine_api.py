"""엔진 API 띄우기: 가짜 docker로 매매 컨테이너와 견주고, 실제로 띄우지 않는다.

@doc: knowledge/semantic/design/Deploy.md#17-엔진-api-띄우기
"""

import fcntl
import io
import json
import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from roboframework.services import cli
from roboframework.services.engine_api import (
    EXIT_BAD_SETTINGS,
    EXIT_MISMATCH,
    EXIT_OK,
    EXIT_PORT_IN_USE,
    EXIT_RUNNING,
    api_running,
    read_env_file,
    run_cli,
)

RISK_ENV = "ROBOFRAMEWORK_RISK_SETTINGS=/risk/risk.toml"


class FakeDocker:
    """docker를 흉내 낸다. 매매 컨테이너의 붙인 폴더를 정할 수 있다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.mounts: list[dict[str, str]] | None = None
        self.risk_line = RISK_ENV
        self.missing = False
        self.list_error = ""
        self.state = "running"
        # 더 있는 매매 컨테이너: 번호 -> (상태, 붙인 폴더)
        self.others: dict[str, tuple[str, list[dict[str, str]]]] = {}

    def __call__(self, args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        args = list(args)
        self.calls.append(args)
        if self.missing:
            raise FileNotFoundError("docker")
        if args[:2] == ["container", "ls"]:
            if self.list_error:
                return subprocess.CompletedProcess(args, 1, "", self.list_error)
            assert "--all" in args
            ids = ([] if self.mounts is None else ["abc"]) + list(self.others)
            return subprocess.CompletedProcess(args, 0, "".join(f"{i}\n" for i in ids), "")
        if args[:2] == ["container", "inspect"]:
            state, mounts = self.others.get(args[-1], (self.state, self.mounts))
            text = f"{state}\n{json.dumps(mounts)}\n{self.risk_line}\n"
            return subprocess.CompletedProcess(args, 0, text, "")
        raise AssertionError(args)


class World:
    """임시 폴더의 계좌·위험 관리·목표·데이터 폴더와 환경 변수 파일.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.folders = {name: root / name for name in ("trading", "risk", "targets", "data")}
        for folder in self.folders.values():
            folder.mkdir()
        self.env_file = root / ".env"
        self.values = {
            "ROBOFRAMEWORK_TRADING_DIR": str(self.folders["trading"]),
            "ROBOFRAMEWORK_RISK_DIR": str(self.folders["risk"]),
            "ROBOFRAMEWORK_TARGETS_DIR": str(self.folders["targets"]),
            "ROBOFRAMEWORK_DATA_DIR": str(self.folders["data"]),
            "KIS_PAPER_APP_KEY": "secret-value",
            "SUPABASE_URL": "https://example.supabase.co",
        }
        self.write()
        self.docker = FakeDocker()
        self.shell: dict[str, str] = {"HOME": str(root / "home"), "PATH": "/usr/bin"}
        self.started: list[tuple[list[str], dict[str, str]]] = []
        self.running = False
        self.port_free = True

    def write(self) -> None:
        self.env_file.write_text("".join(f"{k}={v}\n" for k, v in self.values.items()))

    def mount_same(self) -> None:
        self.docker.mounts = [
            {"Source": str(self.folders[name]), "Destination": f"/{name}"}
            for name in ("trading", "risk", "targets", "data")
        ]

    def run(self, action: str, *, as_json: bool = True) -> tuple[int, dict | str]:
        out = io.StringIO()
        code = run_cli(
            action,
            env_file=self.env_file,
            port=8731,
            as_json=as_json,
            environ=self.shell,
            docker=self.docker,
            execute=lambda argv, env: self.started.append((argv, env)),
            is_running=lambda token: self.running,
            is_port_free=lambda port: self.port_free,
            python="/venv/bin/python",
            out=out,
        )
        return code, (json.loads(out.getvalue()) if as_json else out.getvalue())


@pytest.fixture
def world(tmp_path: Path) -> World:
    """매매 컨테이너가 돌지 않는 기본 상태.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    return World(tmp_path)


def test_same_folders_start_the_api_with_only_the_needed_values(world: World) -> None:
    """폴더가 같으면 띄우고, 위험 관리 파일은 폴더와 이름을 이은 호스트 경로이며 키는 넘기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.mount_same()
    code, body = world.run("run")
    assert code == EXIT_OK and body["state"] == "ready" and body["container"] == "running"
    (argv, env), = world.started
    assert argv == ["/venv/bin/python", "-m", "roboframework.api", "--host", "127.0.0.1",
                    "--port", "8731"]
    assert env["ROBOFRAMEWORK_TRADING_DIR"] == str(world.folders["trading"])
    assert env["ROBOFRAMEWORK_RISK_SETTINGS"] == str(world.folders["risk"] / "risk.toml")
    assert env["ROBOFRAMEWORK_TARGETS_DIR"] == str(world.folders["targets"])
    assert env["SUPABASE_URL"] == "https://example.supabase.co"
    assert "KIS_PAPER_APP_KEY" not in env
    assert "secret-value" not in json.dumps(body)
    assert body["token_file"] == str(world.folders["trading"] / "api" / "token")
    inspect = [call for call in world.docker.calls if call[:2] == ["container", "inspect"]]
    assert "{{json .Mounts}}" in inspect[0][3] and "ROBOFRAMEWORK_RISK_SETTINGS" in inspect[0][3]


@pytest.mark.parametrize("folder", ["trading", "risk", "targets"])
def test_different_folder_stops(world: World, tmp_path: Path, folder: str) -> None:
    """매매 컨테이너의 계좌·위험 관리·목표 폴더가 다르면 띄우지 않고 5다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.mount_same()
    other = tmp_path / "other"
    other.mkdir()
    for mount in world.docker.mounts or []:
        if mount["Destination"] == f"/{folder}":
            mount["Source"] = str(other)
    code, body = world.run("run")
    assert code == EXIT_MISMATCH and body["state"] == "mismatch"
    assert f"/{folder}" in body["problems"][0]
    assert world.started == []
    code, _ = world.run("check")
    assert code == EXIT_MISMATCH


def test_missing_risk_folder_on_api_side_stops_when_container_has_it(world: World) -> None:
    """매매 컨테이너는 위험 관리 폴더를 붙였는데 엔진 API 쪽에 없으면 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.mount_same()
    del world.values["ROBOFRAMEWORK_RISK_DIR"]
    world.write()
    code, body = world.run("check")
    assert code == EXIT_MISMATCH and "/risk" in " ".join(body["problems"])


def test_different_risk_file_name_stops(world: World) -> None:
    """위험 관리 파일 이름이 다르면 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.mount_same()
    world.docker.risk_line = "ROBOFRAMEWORK_RISK_SETTINGS=/risk/other.toml"
    code, body = world.run("check")
    assert code == EXIT_MISMATCH and "other.toml" in body["problems"][0]


def test_symlinked_same_folder_is_the_same(world: World, tmp_path: Path) -> None:
    """실제 경로로 견주므로 링크를 거친 같은 폴더는 같다. 데이터 폴더가 다르면 경고만 한다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.mount_same()
    link = tmp_path / "link"
    link.symlink_to(world.folders["trading"])
    world.values["ROBOFRAMEWORK_TRADING_DIR"] = str(link)
    world.values["ROBOFRAMEWORK_DATA_DIR"] = str(tmp_path)
    world.write()
    code, body = world.run("check")
    assert code == EXIT_OK and body["problems"] == []
    assert any("/data" in warning for warning in body["warnings"])


def test_shell_and_env_file_disagree_stops(world: World, tmp_path: Path) -> None:
    """셸과 환경 변수 파일의 값이 다르면 어느 것이 컨테이너의 값인지 몰라 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.shell["ROBOFRAMEWORK_TARGETS_DIR"] = str(tmp_path)
    code, body = world.run("check")
    assert code == EXIT_MISMATCH and "셸의 ROBOFRAMEWORK_TARGETS_DIR" in body["problems"][0]
    del world.shell["ROBOFRAMEWORK_TARGETS_DIR"]
    world.shell["ROBOFRAMEWORK_RISK_SETTINGS"] = "/elsewhere/risk.toml"
    code, body = world.run("check")
    assert code == EXIT_MISMATCH and "ROBOFRAMEWORK_RISK_SETTINGS" in body["problems"][0]


def test_shell_value_alone_is_used(world: World, tmp_path: Path) -> None:
    """환경 변수 파일에 없고 셸에만 있으면 셸의 값을 쓴다(Compose와 같은 차례).

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    other = tmp_path / "targets2"
    other.mkdir()
    del world.values["ROBOFRAMEWORK_TARGETS_DIR"]
    world.write()
    world.shell["ROBOFRAMEWORK_TARGETS_DIR"] = str(other)
    code, body = world.run("check")
    assert code == EXIT_OK and body["settings"]["targets_dir"] == str(other)


@pytest.mark.parametrize(
    ("setup", "container"),
    [
        (lambda docker: None, "not_running"),
        (lambda docker: setattr(docker, "missing", True), "no_docker"),
        (
            lambda docker: setattr(
                docker, "list_error", "Cannot connect to the Docker daemon at unix:///x\n"
            ),
            "daemon_off",
        ),
    ],
)
def test_no_running_container_lets_it_start(world: World, setup, container: str) -> None:
    """매매 컨테이너가 돌지 않거나 docker가 없거나 꺼져 있으면 띄운다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    setup(world.docker)
    code, body = world.run("check")
    assert code == EXIT_OK and body["container"] == container and body["state"] == "ready"
    warned = any("Docker가 꺼져 있어" in warning for warning in body["warnings"])
    assert warned is (container == "daemon_off")


def test_docker_permission_error_stops(world: World) -> None:
    """docker가 권한 없음으로 실패하면 견줄 수 없어 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.docker.list_error = "permission denied while trying to connect\n"
    code, body = world.run("run")
    assert code == EXIT_MISMATCH and body["container"] == "unreachable"
    assert world.started == []


def test_already_running(world: World) -> None:
    """이미 떠 있으면 check는 0과 running, run은 띄우지 않고 3이다.

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """
    world.running = True
    code, body = world.run("check")
    assert code == EXIT_OK and body["state"] == "running"
    code, body = world.run("run")
    assert code == EXIT_RUNNING and world.started == []
    code, text = world.run("check", as_json=False)
    assert isinstance(text, str) and text.startswith("떠 있음")


def test_lock_file_tells_whether_the_api_runs(tmp_path: Path) -> None:
    """잠금 파일을 남이 잡고 있으면 떠 있고, 없으면 만들지 않고 떠 있지 않다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    token = tmp_path / "api" / "token"
    assert api_running(token) is False
    assert not (tmp_path / "api").exists()
    token.parent.mkdir()
    lock = token.with_name("token.lock")
    with open(lock, "a+b") as held:
        fcntl.flock(held.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert api_running(token) is True
    assert api_running(token) is False


def test_port_in_use(world: World) -> None:
    """떠 있지 않은데 포트를 남이 쓰면 4다.

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """
    world.port_free = False
    code, body = world.run("run")
    assert code == EXIT_PORT_IN_USE and body["state"] == "port_in_use" and world.started == []


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"ROBOFRAMEWORK_TRADING_DIR": ""}, "is not set"),
        ({"ROBOFRAMEWORK_TRADING_DIR": "relative/path"}, "absolute"),
        ({"ROBOFRAMEWORK_TRADING_DIR": "/nonexistent/trading"}, "not a folder"),
        ({"ROBOFRAMEWORK_TARGETS_DIR": "relative"}, "absolute"),
    ],
)
def test_bad_settings_exit_2(world: World, change: dict[str, str], word: str) -> None:
    """계좌 폴더가 없거나 절대 경로가 아니면 2다.

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """
    world.values.update(change)
    world.write()
    code, body = world.run("run")
    assert code == EXIT_BAD_SETTINGS and word in body["problems"][0] and world.started == []


def test_missing_risk_folder_without_container_is_a_warning(world: World) -> None:
    """매매 컨테이너가 없고 위험 관리 폴더를 정하지 않았으면 띄우되 경고한다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    del world.values["ROBOFRAMEWORK_RISK_DIR"]
    world.write()
    code, body = world.run("check")
    assert code == EXIT_OK and "긴급 정지" in body["warnings"][0]
    _, text = world.run("check", as_json=False)
    assert isinstance(text, str) and "\n-> " in text


def test_env_file_reading_rules(tmp_path: Path) -> None:
    """export, 따옴표, 주석, 같은 이름의 마지막 줄을 setup.sh와 같이 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    path = tmp_path / ".env"
    path.write_text(
        "# 주석\nexport A=/one\nA=/two\nB='/with space'  # 뒤 주석\nC=/plain # 주석\n"
        'D="/quoted"\nE=\n  F=/indented\r\nnot a line\n'
    )
    assert read_env_file(path) == {
        "A": "/two",
        "B": "/with space",
        "C": "/plain",
        "D": "/quoted",
        "E": "",
        "F": "/indented",
    }


def test_unreadable_env_file_exit_2(world: World) -> None:
    """환경 변수 파일을 읽을 수 없으면 2다.

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """
    world.env_file.unlink()
    code, body = world.run("check")
    assert code == EXIT_BAD_SETTINGS and "읽을 수 없다" in body["problems"][0]


def test_cli_parses_engine_api(world: World, monkeypatch, capsys) -> None:
    """명령줄의 engine-api가 이 명령을 부른다.

    @doc: knowledge/semantic/design/Deploy.md#6-명령줄
    """
    empty = world.root / "empty-bin"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))  # docker를 찾지 못하게 한다
    code = cli.main(
        ["engine-api", "check", "--env-file", str(world.env_file), "--port", "1", "--json"],
        environ=world.shell,
    )
    body = json.loads(capsys.readouterr().out)
    assert body["port"] == 1 and body["container"] == "no_docker"
    assert code in (EXIT_OK, EXIT_PORT_IN_USE)


@pytest.mark.parametrize("state", ["exited", "created", "restarting"])
def test_stopped_container_with_other_folders_stops(world: World, tmp_path: Path, state: str) -> None:
    """멈췄거나 만들어지기만 한 매매 컨테이너도 견주어, 폴더가 다르면 5로 멈춘다. 되살아나면 옛 폴더를 본다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    old = tmp_path / "old-trading"
    old.mkdir()
    world.mount_same()
    world.docker.state = state
    world.docker.mounts[0] = {"Source": str(old), "Destination": "/trading"}
    code, body = world.run("run")
    assert code == EXIT_MISMATCH and world.started == []
    assert any(f"멈춘 매매 컨테이너({state})의 /trading" in problem for problem in body["problems"])


def test_stopped_container_with_same_folders_lets_it_start(world: World) -> None:
    """멈춘 컨테이너의 폴더가 같으면 띄우고 container는 stopped다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.mount_same()
    world.docker.state = "exited"
    code, body = world.run("check")
    assert code == EXIT_OK and body["container"] == "stopped"


def test_every_trading_container_is_compared(world: World, tmp_path: Path) -> None:
    """도는 컨테이너가 같아도 남은 멈춘 컨테이너가 다르면 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    old = tmp_path / "old-risk"
    old.mkdir()
    world.mount_same()
    world.docker.others["def"] = ("exited", [{"Source": str(old), "Destination": "/risk"}])
    code, body = world.run("check")
    assert code == EXIT_MISMATCH
    inspected = [call[-1] for call in world.docker.calls if call[:2] == ["container", "inspect"]]
    assert inspected == ["abc", "def"]


def test_mismatch_comes_before_already_running(world: World, tmp_path: Path) -> None:
    """이미 떠 있어도 폴더가 다르면 3이나 0보다 5를 먼저 낸다. 앱이 떠 있는 동안 다시 확인할 때 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#173-명령과-종료-코드
    """
    old = tmp_path / "old-targets"
    old.mkdir()
    world.mount_same()
    world.docker.mounts[2] = {"Source": str(old), "Destination": "/targets"}
    world.running = True
    assert world.run("check")[0] == EXIT_MISMATCH
    assert world.run("run")[0] == EXIT_MISMATCH


def test_experiment_values_are_passed_when_set(world: World, tmp_path: Path) -> None:
    """시도 기록, 운용 시도 기록, 시험 구간 폴더와 운용 시도 번호가 있으면 넘기고 키는 여전히 넘기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    for folder in (tmp_path / "experiments" / "journal", tmp_path / "home" / "allocations", tmp_path / "holdout"):
        folder.mkdir(parents=True)
    world.values |= {
        "ROBOFRAMEWORK_JOURNAL_DIR": str(tmp_path / "experiments" / "journal"),
        "ROBOFRAMEWORK_ALLOCATION_DIR": "~/allocations",
        "ROBOFRAMEWORK_HOLDOUT_DIR": str(tmp_path / "holdout"),
        "ROBOFRAMEWORK_ALLOCATION_TRIAL": "7",
    }
    world.write()
    code, body = world.run("run")
    assert code == EXIT_OK
    assert not any("ROBOFRAMEWORK_JOURNAL_DIR" in warning for warning in body["warnings"])
    (_, env), = world.started
    assert env["ROBOFRAMEWORK_JOURNAL_DIR"] == str(tmp_path / "experiments" / "journal")
    assert env["ROBOFRAMEWORK_ALLOCATION_DIR"] == str(tmp_path / "home" / "allocations")
    assert env["ROBOFRAMEWORK_HOLDOUT_DIR"] == str(tmp_path / "holdout")
    assert env["ROBOFRAMEWORK_TARGETS_DIR"] == str(world.folders["targets"])
    assert env["ROBOFRAMEWORK_ALLOCATION_TRIAL"] == "7"
    assert "KIS_PAPER_APP_KEY" not in env


def test_missing_experiment_values_are_not_passed(world: World) -> None:
    """없으면 넘기지 않고 멈추지도 않는다. 시도 기록 폴더가 없으면 경고만 한다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    code, body = world.run("run")
    assert code == EXIT_OK and body["state"] == "ready"
    assert any("ROBOFRAMEWORK_JOURNAL_DIR" in warning for warning in body["warnings"])
    (_, env), = world.started
    for name in (
        "ROBOFRAMEWORK_JOURNAL_DIR",
        "ROBOFRAMEWORK_ALLOCATION_DIR",
        "ROBOFRAMEWORK_HOLDOUT_DIR",
        "ROBOFRAMEWORK_ALLOCATION_TRIAL",
        "ROBOFRAMEWORK_RESEARCH_SETTINGS",
        "ROBOFRAMEWORK_CONFIRMATION_DIR",
        "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
        "ROBOFRAMEWORK_AGENTS_DIR",
    ):
        assert name not in env


def test_values_of_the_candidate_view_are_passed_when_set(world: World, tmp_path: Path) -> None:
    """후보의 한눈 보기가 읽는 연구 설정 파일과 확인 장부 둘, 에이전트 화면의 폴더를 넘긴다. 엔진 API가 읽는 이름과 같다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    from roboframework.api import settings as api_settings

    (tmp_path / "research.json").write_text("{}")
    values = {api_settings.RESEARCH_SETTINGS_ENV: str(tmp_path / "research.json")}
    folders = ("CONFIRMATION_DIR_ENV", "PORTFOLIO_CONFIRMATION_DIR_ENV", "AGENTS_DIR_ENV")
    for name in (getattr(api_settings, folder) for folder in folders):
        (tmp_path / name).mkdir()
        values[name] = str(tmp_path / name)
    world.values |= values
    world.write()
    code, body = world.run("run")
    (_, env), = world.started
    assert code == EXIT_OK and {name: env.get(name) for name in values} == values
    assert not any(name in warning for name in values for warning in body["warnings"])


@pytest.mark.parametrize(
    ("values", "shell", "word"),
    [
        ({"ROBOFRAMEWORK_RESEARCH_SETTINGS": "/no/such/settings.json"}, {}, "파일 /no/such/settings.json가 없어"),
        ({"ROBOFRAMEWORK_CONFIRMATION_DIR": "/no/such/ledger"}, {}, "폴더 /no/such/ledger가 없어"),
        ({"ROBOFRAMEWORK_AGENTS_DIR": "/no/such/agents"}, {}, "폴더 /no/such/agents가 없어"),
        ({"ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR": "ledger"}, {}, "절대 경로가 아니어서"),
        ({"ROBOFRAMEWORK_JOURNAL_DIR": "relative/journal"}, {}, "절대 경로가 아니어서"),
        ({"ROBOFRAMEWORK_JOURNAL_DIR": "/no/such/journal"}, {}, "폴더 /no/such/journal가 없어"),
        ({"ROBOFRAMEWORK_ALLOCATION_TRIAL": "abc"}, {}, "양의 정수가 아니어서"),
        ({"ROBOFRAMEWORK_ALLOCATION_TRIAL": "0"}, {}, "양의 정수가 아니어서"),
        ({"ROBOFRAMEWORK_HOLDOUT_DIR": "/a"}, {"ROBOFRAMEWORK_HOLDOUT_DIR": "/b"}, "달라 넘기지 않는다"),
        ({}, {"ROBOFRAMEWORK_ALLOCATION_DIR": "/no/such/allocations"}, "없어 넘기지 않는다"),
    ],
)
def test_bad_model_values_are_dropped_with_a_warning(
    world: World, values: dict[str, str], shell: dict[str, str], word: str
) -> None:
    """모델 화면만 쓰는 값이 틀리거나 셸과 다르거나 폴더가 없으면 엔진 API를 막지 않고 그 값만 빼고 경고한다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.values |= values
    world.write()
    world.shell |= shell
    code, body = world.run("run")
    assert code == EXIT_OK and body["state"] == "ready"
    assert any(word in warning for warning in body["warnings"]), body["warnings"]
    (_, env), = world.started
    for name in (*values, *shell):
        assert name not in env


def test_service_secret_file_paths_are_passed(world: World, tmp_path: Path) -> None:
    """서비스마다 나눈 키 파일의 경로(값이 아님)를 넘긴다. 아직 없어도 넘기고, 틀리면 빼고 경고한다.

    @doc: knowledge/semantic/design/Deploy.md#172-매매-컨테이너와-같은-폴더인지-확인
    """
    world.values |= {
        "ROBOFRAMEWORK_COLLECTION_SECRETS_FILE": str(tmp_path / "secrets-collection.json"),
        "ROBOFRAMEWORK_TRADING_SECRETS_FILE": "~/secrets-trading.json",
        "ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE": "relative.json",
    }
    world.write()
    world.shell |= {"ROBOFRAMEWORK_REALTIME_SECRETS_FILE": str(tmp_path / "secrets-realtime.json")}
    code, body = world.run("run")
    assert code == EXIT_OK and body["state"] == "ready"
    (_, env), = world.started
    assert env["ROBOFRAMEWORK_COLLECTION_SECRETS_FILE"] == str(tmp_path / "secrets-collection.json")
    assert env["ROBOFRAMEWORK_TRADING_SECRETS_FILE"] == str(tmp_path / "home" / "secrets-trading.json")
    assert env["ROBOFRAMEWORK_REALTIME_SECRETS_FILE"] == str(tmp_path / "secrets-realtime.json")
    assert "ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE" not in env
    assert any("ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE" in warning for warning in body["warnings"])
