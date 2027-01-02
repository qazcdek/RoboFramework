"""Compose 구성 셋과 이미지 둘의 컨테이너 통합 테스트.

이미지는 시험용 태그(`:it`)로 만들고 Compose 프로젝트는 시험용 이름으로 띄워, 사용자가 띄운 구성과
그 이미지를 건드리지 않는다.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from roboframework.allocation import KisCostModel
from roboframework.backtest import ResearchSettings
from roboframework.services.collection_settings import CollectionJob, jobs_from_env
from roboframework.services.targets import TargetsServiceSettings
from roboframework.trading.bundle_month import Bundle
from roboframework.trading.live_ledger import enter_change, open_ledger, plan_change

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"
COMPOSE_FILE = DEPLOY / "compose.yaml"
COLLECTION_FILE = DEPLOY / "compose.collection.yaml"
COLLECTION_SECRETS_FILE = DEPLOY / "compose.collection.secrets.yaml"
COLLECTION_TELEGRAM_FILE = DEPLOY / "compose.collection.telegram.yaml"
EXPERIMENTS_FILE = DEPLOY / "compose.experiments.yaml"
HOMEWORK_FILE = DEPLOY / "compose.homework.yaml"
TRADING_FILE = DEPLOY / "compose.trading.yaml"
TRADING_ALLOCATION_FILE = DEPLOY / "compose.trading.allocation.yaml"
TRADING_SECRETS_FILE = DEPLOY / "compose.trading.secrets.yaml"
TRADING_FULL_HISTORY_FILE = DEPLOY / "compose.trading.full-history.yaml"
TRADING_POLICY_POINTER_FILE = DEPLOY / "compose.trading.policy-pointer.yaml"
TRADING_FEEDBACK_FILE = DEPLOY / "compose.trading.feedback.yaml"
TRADING_AGENTS_FILE = DEPLOY / "compose.trading.agents.yaml"
TRADING_CONFIRMATIONS_FILE = DEPLOY / "compose.trading.confirmations.yaml"
TRADING_RETRAIN_FILE = DEPLOY / "compose.trading.retrain.yaml"
TRADING_BUNDLE_FILE = DEPLOY / "compose.trading.bundle.yaml"
TRADING_LIVE_LEDGER_FILE = DEPLOY / "compose.trading.live-ledger.yaml"
REALTIME_FILE = DEPLOY / "compose.realtime.yaml"
REALTIME_SECRETS_FILE = DEPLOY / "compose.realtime.secrets.yaml"
SERVICES = ("training", "inference")
NON_ROOT_USER = "10001:10001"
HEARTBEAT_INTERVAL = "1"
COMMAND_TIMEOUT = 1800
RESTART_TIMEOUT = 60.0
TEST_IMAGES = {
    "ROBOFRAMEWORK_GPU_IMAGE": "roboframework-gpu:it",
    "ROBOFRAMEWORK_COLLECTION_IMAGE": "roboframework-collection:it",
}
GPU_REQUEST = [{"driver": "nvidia", "count": -1, "capabilities": ["gpu"]}]
SECRET_PATHS = {
    "ROBOFRAMEWORK_SECRETS_KEY_FILE": "/run/roboframework/secrets.key",
    "ROBOFRAMEWORK_SECRETS_FILE": "/run/roboframework/secrets.json",
}


def run_docker(
    *args: str, env: dict[str, str] | None = None, check: bool = True
) -> subprocess.CompletedProcess[str]:
    """`docker` 명령을 실행한다. check면 실패할 때 표준 오류를 담아 테스트를 실패시킨다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    docker = shutil.which("docker")
    if docker is None:
        pytest.fail("ROBOFRAMEWORK_DOCKER_TESTS=1 but the docker command is not available")
    result = subprocess.run(
        [docker, *args],
        capture_output=True,
        text=True,
        env={**os.environ, **TEST_IMAGES, **(env or {})},
        timeout=COMMAND_TIMEOUT,
        check=False,
    )
    if check and result.returncode != 0:
        pytest.fail(
            f"docker {' '.join(args)} exited {result.returncode}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result


def compose_config(
    file: Path, env: dict[str, str] | None = None, *overlays: Path
) -> dict[str, Any]:
    """`docker compose config`가 해석한 서비스들. overlays는 file 뒤에 덧붙이는 구성이다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    files = [argument for path in (file, *overlays) for argument in ("-f", str(path))]
    output = run_docker("compose", *files, "config", "--format", "json", env=env).stdout
    return json.loads(output)["services"]


def _folders(tmp_path: Path) -> dict[str, str]:
    """수집과 실험이 요구하는 폴더와 키. 키는 가짜다."""
    folders = {}
    for name in ("data", "experiments", "journal"):
        (tmp_path / name).mkdir(exist_ok=True)
        folders[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    return {**folders, "KIS_APP_KEY": "test-key", "KIS_APP_SECRET": "test-secret"}


def _host_user() -> str:
    return f"{os.getuid()}:{os.getgid()}"


class ComposeProject:
    """테스트 전용 이름으로 띄운 Compose 프로젝트 하나.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """

    def __init__(self, file: Path, name: str, env: dict[str, str] | None = None) -> None:
        self.file = file
        self.name = name
        self.env = {"ROBOFRAMEWORK_HEARTBEAT_INTERVAL": HEARTBEAT_INTERVAL, **(env or {})}

    def compose(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        """이 프로젝트에 `docker compose` 명령을 실행한다."""
        return run_docker(
            "compose", "-f", str(self.file), "-p", self.name, *args, env=self.env, check=check
        )

    def inspect(self, service: str) -> dict[str, Any]:
        """서비스 컨테이너의 `docker inspect` 결과를 돌려준다."""
        container_id = self.compose("ps", "--all", "--quiet", service).stdout.strip()
        assert container_id, f"no container for service {service}"
        return json.loads(run_docker("inspect", container_id).stdout)[0]


def _project_name() -> str:
    return f"roboframework-it-{uuid.uuid4().hex[:8]}"


@pytest.fixture(scope="module")
def compose_project() -> Iterator[ComposeProject]:
    """GPU 이미지를 만들고 두 서비스를 healthy까지 띄운 뒤, 끝나면 컨테이너와 네트워크를 지운다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    project = ComposeProject(COMPOSE_FILE, _project_name())
    try:
        project.compose("up", "--build", "--detach", "--wait", "--wait-timeout", "180")
        yield project
    finally:
        project.compose("down", "--remove-orphans", "--timeout", "10", check=False)


def _is_healthy(container: dict[str, Any]) -> bool:
    state = container["State"]
    return state["Running"] and state.get("Health", {}).get("Status") == "healthy"


def _volumes(service: dict[str, Any]) -> dict[str, tuple[str, bool]]:
    return {
        item["target"]: (item["source"], bool(item.get("read_only", False)))
        for item in service["volumes"]
    }


def test_engine_config_requests_the_gpu_without_keys_or_ports() -> None:
    """4절: 학습·추론은 GPU 이미지로 GPU를 요청하고, 키·포트·볼륨 없이 CPU로 가지 않게 둔다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    services = compose_config(COMPOSE_FILE)

    assert set(services) == set(SERVICES)
    for name, service in services.items():
        assert service["command"] == ["run", name]
        assert service["build"]["target"] == "gpu"
        assert service["image"] == TEST_IMAGES["ROBOFRAMEWORK_GPU_IMAGE"]
        assert service["restart"] == "unless-stopped"
        assert service["init"] is True
        assert service["user"] == NON_ROOT_USER
        assert service["read_only"] is True
        assert service["environment"] == {
            "ROBOFRAMEWORK_HEARTBEAT_INTERVAL": "10",
            "ROBOFRAMEWORK_DEVICE": "cuda",
        }
        assert service["deploy"]["resources"]["reservations"]["devices"] == GPU_REQUEST
        for absent in ("env_file", "secrets", "ports", "volumes", "devices"):
            assert absent not in service, f"{name} must not have {absent}"


@pytest.fixture
def fake_registry() -> Iterator[tuple[str, list[str]]]:
    """이 컴퓨터에서만 듣는 가짜 이미지 저장소의 주소와, 받은 요청의 경로. 무엇을 물어도 없다고 답한다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_error(404)

        do_HEAD = do_GET

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"localhost:{server.server_port}", asked
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "files",
    [
        (COMPOSE_FILE,),
        (COLLECTION_FILE,),
        (EXPERIMENTS_FILE,),
        (HOMEWORK_FILE,),
        (REALTIME_FILE,),
        (TRADING_FILE, TRADING_FEEDBACK_FILE),
    ],
    ids=lambda files: files[-1].stem,
)
def test_a_missing_image_is_not_looked_for_outside(
    files: tuple[Path, ...], tmp_path: Path, fake_registry: tuple[str, list[str]]
) -> None:
    """없는 이미지로 띄워도 저장소에 이름을 묻지 않는다. 이름이 이 컴퓨터의 주소라 막기가 풀려도 밖으로 나가지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#3-이미지
    """
    address, asked = fake_registry
    text = "".join(file.read_text() for file in files)
    env = {name: str(tmp_path / name.lower()) for name in re.findall(r"\$\{([A-Z_]+):\?", text)}
    env |= {name: f"{address}/it-missing:x" for name in TEST_IMAGES}
    env["TELEGRAM_CHAT_ID"] = "1"
    # 저장소 루트의 .env를 읽지 않게 빈 파일을 준다.
    (tmp_path / "empty.env").touch()
    project = ("compose", "--env-file", str(tmp_path / "empty.env"), "-p", _project_name())
    project += tuple(argument for file in files for argument in ("-f", str(file)))
    # 붙일 자리가 없으면 이미지를 찾기 앞에 멈추므로 구성이 말하는 자리를 임시 폴더 안에 만들어 준다.
    config = json.loads(run_docker(*project, "config", "--format", "json", env=env).stdout)
    for service in config["services"].values():
        for source in (Path(volume["source"]) for volume in service.get("volumes", [])):
            if source.is_relative_to(tmp_path):
                (source.parent if source.suffix else source).mkdir(parents=True, exist_ok=True)
                if source.suffix:
                    source.touch()
    try:
        for command in (("create", "--no-build"), ("up", "--no-build", "--detach")):
            done = run_docker(*project, *command, env=env, check=False)
            assert done.returncode != 0 and "No such image" in done.stderr, done.stderr
            assert asked == []
        run_docker(*project, "create", "--no-build", "--pull", "missing", env=env, check=False)
        assert asked != []
    finally:
        run_docker(*project, "down", "--remove-orphans", env=env, check=False)


def test_collection_config_uses_the_small_image_without_gpu(tmp_path: Path) -> None:
    """4.1절: 수집은 작은 이미지로 GPU를 요청하지 않고, 데이터 폴더와 키를 받으며 다시 켜도 뜬다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = _folders(tmp_path)
    services = compose_config(COLLECTION_FILE, env)

    assert set(services) == {"collection"}
    service = services["collection"]
    assert service["build"]["target"] == "collection"
    assert service["image"] == TEST_IMAGES["ROBOFRAMEWORK_COLLECTION_IMAGE"]
    assert service["command"] == ["run", "collection"]
    assert service["user"] == NON_ROOT_USER
    assert service["read_only"] is True
    assert service["restart"] == "unless-stopped"
    assert "deploy" not in service and "devices" not in service
    assert service["environment"]["ROBOFRAMEWORK_DATA_DIR"] == "/data"
    assert service["environment"]["KIS_APP_KEY"] == "test-key"
    # 켤 수집을 비워 넘겨 서비스의 기본값(공시 포함)을 쓰게 하고(8.1절), 키는 저장소에 있으면 비어도 된다.
    collect = service["environment"]["ROBOFRAMEWORK_COLLECT"]
    assert collect == ""
    assert CollectionJob.DISCLOSURES in jobs_from_env({"ROBOFRAMEWORK_COLLECT": collect})
    assert "DART_API_KEY" in service["environment"]
    assert "ROBOFRAMEWORK_DEVICE" not in service["environment"]
    # 키 저장소의 자리만 가리키고 붙이지는 않는다(4.1.1절).
    assert SECRET_PATHS.items() <= service["environment"].items()
    assert _volumes(service) == {"/data": (env["ROBOFRAMEWORK_DATA_DIR"], False)}

    user = _host_user()
    owned = compose_config(COLLECTION_FILE, {**env, "ROBOFRAMEWORK_COLLECTION_USER": user})
    assert owned["collection"]["user"] == user


def test_collection_secrets_overlay_mounts_the_store_read_only(tmp_path: Path) -> None:
    """4.1.1절: 덧붙임 구성은 열쇠 파일과 수집용 저장 파일을 읽기 전용으로 붙이고, 경로 변수로 바꿀 수 있다.

    덧붙임 없이는 키가 없어도 구성이 해석된다(키 저장소나 서비스가 키를 정한다).

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    folders = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    keyless = compose_config(COLLECTION_FILE, folders)["collection"]
    assert keyless["environment"]["KIS_APP_KEY"] == ""
    assert keyless["environment"]["KIS_APP_SECRET"] == ""

    home = tmp_path / "home"
    env = {**folders, "HOME": str(home), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    service = compose_config(COLLECTION_FILE, env, COLLECTION_SECRETS_FILE)["collection"]
    assert SECRET_PATHS.items() <= service["environment"].items()
    assert _volumes(service) == {
        "/data": (env["ROBOFRAMEWORK_DATA_DIR"], False),
        SECRET_PATHS["ROBOFRAMEWORK_SECRETS_KEY_FILE"]: (
            str(home / ".config/roboframework/secrets.key"),
            True,
        ),
        SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]: (
            str(home / ".local/share/roboframework/secrets-collection.json"),
            True,
        ),
    }
    assert all(not item["bind"]["create_host_path"] for item in service["volumes"])

    moved = {
        "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(tmp_path / "elsewhere" / "k.key"),
        "ROBOFRAMEWORK_COLLECTION_SECRETS_FILE": str(tmp_path / "elsewhere" / "s.json"),
        # 기존 저장소의 변수는 수집 컨테이너에 붙일 파일을 바꾸지 않는다.
        "ROBOFRAMEWORK_SECRETS_FILE": str(tmp_path / "elsewhere" / "all.json"),
    }
    service = compose_config(COLLECTION_FILE, {**env, **moved}, COLLECTION_SECRETS_FILE)
    sources = {target: source for target, (source, _) in _volumes(service["collection"]).items()}
    assert sources[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_KEY_FILE"]] == moved[
        "ROBOFRAMEWORK_SECRETS_KEY_FILE"
    ]
    assert sources[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]] == moved["ROBOFRAMEWORK_COLLECTION_SECRETS_FILE"]


def test_collection_telegram_overlay_lets_the_disk_notice_reach_the_bot(tmp_path: Path) -> None:
    """8.7절: 덧붙임 구성은 텔레그램 폴더를 쓰기로 붙이고 한도를 넘긴다. 없으면 텔레그램 폴더가 없다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = dict(_folders(tmp_path))
    plain = compose_config(COLLECTION_FILE, env)["collection"]
    assert "ROBOFRAMEWORK_TELEGRAM_DIR" not in plain["environment"]
    (tmp_path / "telegram").mkdir()
    env["ROBOFRAMEWORK_TELEGRAM_DIR"] = str(tmp_path / "telegram")
    service = compose_config(COLLECTION_FILE, env, COLLECTION_TELEGRAM_FILE)["collection"]
    assert service["environment"]["ROBOFRAMEWORK_TELEGRAM_DIR"] == "/telegram"
    assert service["environment"]["ROBOFRAMEWORK_DISK_ALERT_GB"] == "30"
    assert _volumes(service)["/telegram"] == (str(tmp_path / "telegram"), False)


def test_experiments_config_mounts_data_read_only_and_journal_writable(tmp_path: Path) -> None:
    """4.2절: 실험은 GPU 이미지로 GPU를 요청하고, 데이터와 실험 파일은 읽기 전용, 시도 기록은 쓰기다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {**_folders(tmp_path), "ROBOFRAMEWORK_COLLECTION_USER": _host_user()}
    service = compose_config(EXPERIMENTS_FILE, env)["experiments"]

    assert service["build"]["target"] == "gpu"
    assert service["entrypoint"] == ["python", "-m", "roboframework.experiments"]
    assert service["restart"] == "no"
    assert service["user"] == _host_user()
    assert service["environment"] == {"ROBOFRAMEWORK_DEVICE": "cuda"}
    assert service["deploy"]["resources"]["reservations"]["devices"] == GPU_REQUEST
    assert _volumes(service) == {
        "/data": (env["ROBOFRAMEWORK_DATA_DIR"], True),
        "/experiments": (env["ROBOFRAMEWORK_EXPERIMENTS_DIR"], True),
        "/journal": (env["ROBOFRAMEWORK_JOURNAL_DIR"], False),
    }


def test_homework_config_writes_only_the_records(tmp_path: Path) -> None:
    """숙제는 GPU 이미지로 다시 켜도 이어지고, 데이터·연구 설정·실험 폴더는 읽기 전용, 기록만 쓰기다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {**_folders(tmp_path), "ROBOFRAMEWORK_COLLECTION_USER": _host_user()}
    for name in ("screenings", "homework"):
        (tmp_path / name).mkdir()
    (tmp_path / "research.json").write_text("{}")
    env |= {
        "ROBOFRAMEWORK_SCREENING_DIR": str(tmp_path / "screenings"),
        "ROBOFRAMEWORK_HOMEWORK_DIR": str(tmp_path / "homework"),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(tmp_path / "research.json"),
    }
    service = compose_config(HOMEWORK_FILE, env)["homework"]

    assert service["build"]["target"] == "gpu"
    assert service["command"] == ["run", "homework"]
    assert service["restart"] == "unless-stopped"
    assert service["user"] == _host_user()
    assert service["read_only"] is True
    assert service["deploy"]["resources"]["reservations"]["devices"] == GPU_REQUEST
    experiments = env["ROBOFRAMEWORK_EXPERIMENTS_DIR"]
    assert _volumes(service) == {
        "/data": (env["ROBOFRAMEWORK_DATA_DIR"], True),
        "/research_settings.json": (env["ROBOFRAMEWORK_RESEARCH_SETTINGS"], True),
        experiments: (experiments, True),
        "/journal": (env["ROBOFRAMEWORK_JOURNAL_DIR"], False),
        "/screenings": (env["ROBOFRAMEWORK_SCREENING_DIR"], False),
        "/homework": (env["ROBOFRAMEWORK_HOMEWORK_DIR"], False),
    }
    assert not any("KIS" in name for name in service["environment"])
    assert service["environment"]["ROBOFRAMEWORK_HOMEWORK_DIR"] == "/homework"



def test_realtime_config_writes_only_the_data_folder_with_its_own_keys(tmp_path: Path) -> None:
    """15.6절: 실시간 호가는 수집 이미지로 GPU 없이 돌고, 데이터와 텔레그램 폴더만 쓰며 목표·계좌·휴장일은 읽기 전용이고
    위험 관리 폴더가 없다. 덧붙임 구성은 실시간용 저장 파일을 읽기 전용으로 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "telegram"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "holidays.json").write_text("{}")
    env["ROBOFRAMEWORK_MARKET_HOLIDAYS"] = str(tmp_path / "holidays.json")
    env |= {"HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    env["ROBOFRAMEWORK_COLLECTION_USER"] = _host_user()

    service = compose_config(REALTIME_FILE, env)["realtime"]
    assert service["image"] == TEST_IMAGES["ROBOFRAMEWORK_COLLECTION_IMAGE"]
    assert service["command"] == ["run", "realtime"]
    assert service["user"] == _host_user() and service["read_only"] is True
    assert service["restart"] == "unless-stopped" and "deploy" not in service
    assert service["environment"]["ROBOFRAMEWORK_REALTIME_SESSIONS"] == "live,paper"
    assert service["environment"]["ROBOFRAMEWORK_DATA_DIR"] == "/data"
    # 15.7: 장중 감시는 기본으로 켜고 끌 수 있으며, 매매 키·계좌 키·텔레그램 토큰을 더하지 않는다.
    assert service["environment"]["ROBOFRAMEWORK_INTRADAY_WATCH"] == "on"
    assert compose_config(REALTIME_FILE, {**env, "ROBOFRAMEWORK_INTRADAY_WATCH": "off"})["realtime"]["environment"]["ROBOFRAMEWORK_INTRADAY_WATCH"] == "off"
    assert not any("ACCOUNT" in name or "SUPABASE" in name for name in service["environment"])
    assert SECRET_PATHS.items() <= service["environment"].items()
    assert not any("RISK" in name or "TELEGRAM_BOT" in name for name in service["environment"])
    assert _volumes(service) == {
        "/data": (env["ROBOFRAMEWORK_DATA_DIR"], False),
        "/market_holidays.json": (env["ROBOFRAMEWORK_MARKET_HOLIDAYS"], True),
        "/targets": (env["ROBOFRAMEWORK_TARGETS_DIR"], True),
        "/trading": (env["ROBOFRAMEWORK_TRADING_DIR"], True),
        "/telegram": (env["ROBOFRAMEWORK_TELEGRAM_DIR"], False),
    }

    volumes = _volumes(compose_config(REALTIME_FILE, env, REALTIME_SECRETS_FILE)["realtime"])
    assert volumes[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_KEY_FILE"]] == (str(tmp_path / "home/.config/roboframework/secrets.key"), True)
    assert volumes[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]] == (
        str(tmp_path / "home/.local/share/roboframework/secrets-realtime.json"),
        True,
    )

def test_collection_image_runs_without_gpu_or_training_libraries(tmp_path: Path) -> None:
    """수집 이미지는 GPU 없이 뜨고 상태를 보이며, PyTorch와 XGBoost가 없다. 서버는 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {**_folders(tmp_path), "ROBOFRAMEWORK_COLLECTION_USER": _host_user()}
    project = ComposeProject(COLLECTION_FILE, _project_name(), env)
    try:
        project.compose("build")
        status = project.compose("run", "--rm", "--pull", "never", "collection", "status")
        assert "꺼져 있음" in status.stdout
        for library in ("torch", "xgboost"):
            found = project.compose(
                "run", "--rm", "--pull", "never", "--entrypoint", "python", "collection", "-c", f"import {library}",
                check=False,
            )
            assert found.returncode != 0
            assert "ModuleNotFoundError" in found.stderr
    finally:
        project.compose("down", "--remove-orphans", "--timeout", "10", check=False)


@pytest.mark.parametrize(
    ("file", "service", "image"),
    [
        (COLLECTION_FILE, "collection", "ROBOFRAMEWORK_COLLECTION_IMAGE"),
        (COMPOSE_FILE, "training", "ROBOFRAMEWORK_GPU_IMAGE"),
    ],
)
def test_images_carry_the_built_rust_extension_without_rust(
    tmp_path: Path, file: Path, service: str, image: str
) -> None:
    """두 이미지 모두 Rust 확장 모듈을 쓰고(NATIVE가 참), 실행 단계에는 Rust와 C 링커가 없다.

    GPU 없이 돌리도록 Compose로 이미지만 만들고 docker run으로 확인한다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    project = ComposeProject(file, _project_name(), _folders(tmp_path))
    project.compose("build", service)
    script = (
        "import shutil, roboframework._native as n; "
        "print(n.NATIVE, [shutil.which(t) for t in ('cargo', 'rustc', 'cc', 'gcc')])"
    )

    found = run_docker(
        "run", "--rm", "--pull", "never", "--entrypoint", "python", TEST_IMAGES[image], "-W", "error", "-c", script
    )

    assert found.stdout.strip() == "True [None, None, None, None]"


@pytest.mark.gpu
def test_services_run_healthy_as_non_root(compose_project: ComposeProject) -> None:
    """두 서비스가 root가 아닌 사용자로 healthy가 되고 시작 로그를 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    for service in SERVICES:
        container = compose_project.inspect(service)

        assert _is_healthy(container), container["State"]
        assert container["Config"]["User"] == NON_ROOT_USER
        assert compose_project.compose("exec", "-T", service, "id", "-u").stdout.strip() == "10001"
        logs = compose_project.compose("logs", "--no-color", service).stdout
        assert f"{service} service started: idle" in logs
        assert f"{service} service alive" in logs


@pytest.mark.gpu
def test_libraries_use_the_gpu_in_the_container(compose_project: ComposeProject) -> None:
    """6.1절: 학습 컨테이너 안에서 PyTorch와 XGBoost가 모두 GPU로 계산한다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    found = compose_project.compose("exec", "-T", "training", "python", "-m",
                                    "roboframework.services", "gpu-check", "--json")

    result = json.loads(found.stdout)
    assert result["usable"] is True, result
    assert [item["library"] for item in result["checks"]] == ["PyTorch", "XGBoost"]


@pytest.mark.gpu
def test_gpu_check_fails_loudly_without_a_gpu() -> None:
    """6.1절: GPU를 주지 않은 컨테이너에서는 CPU로 가지 않고 1로 끝나며 까닭을 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    found = run_docker(
        "run", "--rm", "--pull", "never", TEST_IMAGES["ROBOFRAMEWORK_GPU_IMAGE"], "gpu-check", check=False
    )

    assert found.returncode == 1
    assert "GPU를 쓸 수 없다" in found.stdout
    assert "CPU로 바꾸지 않았다" in found.stdout


@pytest.mark.gpu
def test_experiments_container_reads_data_and_writes_only_the_journal(tmp_path: Path) -> None:
    """4.2절: 실험 컨테이너는 데이터와 실험 파일에 쓰지 못하고, 시도 기록에는 사용자의 파일로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {**_folders(tmp_path), "ROBOFRAMEWORK_COLLECTION_USER": _host_user()}
    project = ComposeProject(EXPERIMENTS_FILE, _project_name(), env)
    script = (
        "touch /journal/written; "
        "touch /data/x 2>/dev/null && echo data-writable; "
        "touch /experiments/x 2>/dev/null && echo experiments-writable; "
        "python -m roboframework.experiments --help >/dev/null && echo experiments-ok"
    )
    try:
        found = project.compose("run", "--rm", "--pull", "never", "--entrypoint", "sh", "experiments", "-c", script)
    finally:
        project.compose("down", "--remove-orphans", "--timeout", "10", check=False)

    assert found.stdout.split() == ["experiments-ok"]
    written = tmp_path / "journal" / "written"
    assert (written.stat().st_uid, written.stat().st_gid) == (os.getuid(), os.getgid())
    assert list((tmp_path / "data").iterdir()) == []


@pytest.mark.gpu
def test_killed_service_process_is_restarted(compose_project: ComposeProject) -> None:
    """학습 서비스 프로세스를 죽이면 그 컨테이너만 다시 살아나 healthy가 된다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    training_before = compose_project.inspect("training")
    inference_before = compose_project.inspect("inference")

    # docker-init(PID 1)의 자식이 서비스 프로세스다. 컨테이너가 끝나면 exec도 끊기므로 종료 코드는 보지 않는다.
    compose_project.compose(
        "exec", "-T", "training", "sh", "-c", "kill -KILL $(cat /proc/1/task/1/children)",
        check=False,
    )

    deadline = time.monotonic() + RESTART_TIMEOUT
    training_after = compose_project.inspect("training")
    while not (
        training_after["RestartCount"] > training_before["RestartCount"]
        and _is_healthy(training_after)
    ):
        assert time.monotonic() < deadline, training_after["State"]
        time.sleep(0.5)
        training_after = compose_project.inspect("training")

    assert training_after["Id"] == training_before["Id"]
    assert training_after["State"]["StartedAt"] != training_before["State"]["StartedAt"]
    logs = compose_project.compose("logs", "--no-color", "training").stdout
    assert logs.count("training service started: idle") >= 2

    inference_after = compose_project.inspect("inference")
    assert inference_after["RestartCount"] == inference_before["RestartCount"]
    assert inference_after["State"]["StartedAt"] == inference_before["State"]["StartedAt"]
    assert _is_healthy(inference_after)


def test_trading_config_connects_the_account_risk_and_telegram_folders(tmp_path: Path) -> None:
    """13.6절: 목표는 GPU 이미지로 GPU 없이 목표 폴더에만 쓰고 위험 관리·계좌·텔레그램·키가 없다. 매매와 봇은 수집 이미지다.
    위험 관리 설정은 읽기 전용이고 긴급 정지 폴더는 봇만 쓴다. 키 저장소는 덧붙임 구성으로 서비스마다 다른 저장 파일을 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "risk", "telegram"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "risk" / "risk.toml").write_text("")
    for name, file in (("RESEARCH_SETTINGS", "research.json"), ("MARKET_HOLIDAYS", "holidays.json")):
        (tmp_path / file).write_text("{}")
        env[f"ROBOFRAMEWORK_{name}"] = str(tmp_path / file)
    env |= {"TELEGRAM_CHAT_ID": "1", "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    env["ROBOFRAMEWORK_COLLECTION_USER"] = _host_user()

    services = compose_config(TRADING_FILE, env)
    assert set(services) == {"targets", "trading", "telegram"}
    targets, trading, telegram = services["targets"], services["trading"], services["telegram"]
    assert targets["image"] == TEST_IMAGES["ROBOFRAMEWORK_GPU_IMAGE"]
    assert trading["image"] == TEST_IMAGES["ROBOFRAMEWORK_COLLECTION_IMAGE"]
    assert telegram["image"] == TEST_IMAGES["ROBOFRAMEWORK_COLLECTION_IMAGE"]
    for service in (targets, trading, telegram):
        assert service["restart"] == "unless-stopped"
        assert service["user"] == _host_user()
        assert service["read_only"] is True
        assert "deploy" not in service
        assert all("docker.sock" not in item["source"] for item in service["volumes"])
    for service in (trading, telegram):
        assert service["environment"]["ROBOFRAMEWORK_RISK_SETTINGS"] == "/risk/risk.toml"
        assert SECRET_PATHS.items() <= service["environment"].items()
    assert targets["command"] == ["run", "targets"]
    assert trading["command"] == ["run", "trading"]
    assert telegram["command"] == ["run", "telegram"]
    assert targets["environment"]["ROBOFRAMEWORK_DEVICE"] == "cpu"
    assert not any("SECRET" in name or "KIS" in name or "TELEGRAM" in name or "RISK" in name for name in targets["environment"])
    assert trading["environment"]["ROBOFRAMEWORK_APPROVAL_DAYS"] == "3"
    assert "TELEGRAM_BOT_TOKEN" not in trading["environment"]
    assert "KIS_PAPER_APP_KEY" not in telegram["environment"]
    # 13.8: 올리기의 별칭과 Supabase 주소·공개 키는 매매에만 넘기고, 비면 빈 값이다.
    assert {name: trading["environment"][name] for name in ("ROBOFRAMEWORK_SYNC_ALIAS", "SUPABASE_URL", "SUPABASE_PUBLISHABLE_KEY")} == {
        "ROBOFRAMEWORK_SYNC_ALIAS": "",
        "SUPABASE_URL": "",
        "SUPABASE_PUBLISHABLE_KEY": "",
    }
    assert "ROBOFRAMEWORK_SUPABASE_SESSION" not in trading["environment"]
    assert not any("SUPABASE" in name for name in (*targets["environment"], *telegram["environment"]))
    chosen_alias = compose_config(TRADING_FILE, {**env, "ROBOFRAMEWORK_SYNC_ALIAS": "모의1", "SUPABASE_URL": "https://example.supabase.co"})
    assert chosen_alias["trading"]["environment"]["ROBOFRAMEWORK_SYNC_ALIAS"] == "모의1"
    assert chosen_alias["trading"]["environment"]["SUPABASE_URL"] == "https://example.supabase.co"
    experiments = env["ROBOFRAMEWORK_EXPERIMENTS_DIR"]
    assert _volumes(targets) == {
        "/data": (env["ROBOFRAMEWORK_DATA_DIR"], True),
        "/research_settings.json": (env["ROBOFRAMEWORK_RESEARCH_SETTINGS"], True),
        experiments: (experiments, True),
        "/journal": (env["ROBOFRAMEWORK_JOURNAL_DIR"], True),
        "/targets": (env["ROBOFRAMEWORK_TARGETS_DIR"], False),
        "/market_holidays.json": (env["ROBOFRAMEWORK_MARKET_HOLIDAYS"], True),
    }
    # E918: 주문 명령이 최근가를 데이터 폴더에서 읽는다.
    assert trading["environment"]["ROBOFRAMEWORK_DATA_DIR"] == "/data"
    assert _volumes(trading) == {
        "/data": (env["ROBOFRAMEWORK_DATA_DIR"], True),
        "/targets": (env["ROBOFRAMEWORK_TARGETS_DIR"], True),
        "/trading": (env["ROBOFRAMEWORK_TRADING_DIR"], False),
        "/risk": (env["ROBOFRAMEWORK_RISK_DIR"], True),
        "/telegram": (env["ROBOFRAMEWORK_TELEGRAM_DIR"], False),
        "/market_holidays.json": (env["ROBOFRAMEWORK_MARKET_HOLIDAYS"], True),
    }
    assert _volumes(telegram) == {
        "/telegram": (env["ROBOFRAMEWORK_TELEGRAM_DIR"], False),
        "/trading": (env["ROBOFRAMEWORK_TRADING_DIR"], True),
        "/risk": (env["ROBOFRAMEWORK_RISK_DIR"], False),
        "/risk/risk.toml": (str(tmp_path / "risk" / "risk.toml"), True),
    }

    with_keys = compose_config(TRADING_FILE, env, TRADING_SECRETS_FILE)
    assert _volumes(with_keys["targets"]) == _volumes(targets)
    stores = {"trading": "secrets-trading.json", "telegram": "secrets-telegram.json"}
    for name, store in stores.items():
        volumes = _volumes(with_keys[name])
        assert volumes[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_KEY_FILE"]] == (
            str(tmp_path / "home/.config/roboframework/secrets.key"),
            True,
        )
        assert volumes[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]] == (
            str(tmp_path / "home/.local/share/roboframework" / store),
            True,
        )
    moved = {
        "ROBOFRAMEWORK_TRADING_SECRETS_FILE": str(tmp_path / "t.json"),
        "ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE": str(tmp_path / "b.json"),
    }
    moved_keys = compose_config(TRADING_FILE, {**env, **moved}, TRADING_SECRETS_FILE)
    assert _volumes(moved_keys["trading"])[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]][0] == moved["ROBOFRAMEWORK_TRADING_SECRETS_FILE"]
    assert _volumes(moved_keys["telegram"])[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]][0] == moved["ROBOFRAMEWORK_TELEGRAM_SECRETS_FILE"]


def test_portfolio_names_overlay_mounts_only_the_master_in_telegram(tmp_path: Path) -> None:
    """마스터가 없는 기본 구성에 영향을 주지 않고 봇에만 읽기 전용으로 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#144-명령
    """
    env = _folders(tmp_path)
    for name in ("targets", "trading", "risk", "telegram"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    env.update(ROBOFRAMEWORK_RESEARCH_SETTINGS=str(tmp_path / "research.json"), TELEGRAM_CHAT_ID="1")
    master = tmp_path / "data" / "marketdata" / "master_file"
    before = compose_config(TRADING_FILE, env)
    assert not master.exists() and "ROBOFRAMEWORK_DATA_DIR" not in before["telegram"]["environment"]
    assert "/data/marketdata/master_file" not in _volumes(before["telegram"])

    master.mkdir(parents=True)
    overlay = DEPLOY / "compose.trading.portfolio-names.yaml"
    after = compose_config(TRADING_FILE, env, overlay)
    assert after["targets"] == before["targets"] and after["trading"] == before["trading"]
    mounted = "/data/marketdata/master_file"
    assert _volumes(after["telegram"]) == {**_volumes(before["telegram"]), mounted: (str(master), True)}
    (volume,) = (volume for volume in after["telegram"]["volumes"] if volume["target"] == mounted)
    assert volume["bind"] == {"create_host_path": False}
    assert after["telegram"]["environment"] == {**before["telegram"]["environment"], "ROBOFRAMEWORK_DATA_DIR": "/data"}


def test_policy_pointer_overlay_mounts_only_the_live_folder(tmp_path: Path) -> None:
    """13.7.5절: 덧붙임 구성은 목표와 매매 컨테이너에만 live 폴더를 폴더째 읽기 전용으로 붙이고 그 변수만 바꾼다. `.env`에
    폴더를 적고 덧붙임 구성을 하나라도 빼먹으면 목표 서비스의 시작 검사가 까닭과 함께 거절한다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "risk", "telegram", "targets_models", "allocation"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "risk" / "risk.toml").write_text("")
    for name in ("RESEARCH_SETTINGS", "MARKET_HOLIDAYS"):
        (tmp_path / name).write_text("{}")
        env[f"ROBOFRAMEWORK_{name}"] = str(tmp_path / name)
    env |= {"TELEGRAM_CHAT_ID": "1", "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    env["ROBOFRAMEWORK_COLLECTION_USER"] = _host_user()
    live = tmp_path / "retrain" / "live"
    live.mkdir(parents=True)
    pointed = {**env, "ROBOFRAMEWORK_POLICY_POINTER": str(live)}

    before = compose_config(TRADING_FILE, env, TRADING_ALLOCATION_FILE)
    assert before["targets"]["environment"]["ROBOFRAMEWORK_POLICY_POINTER"] == ""
    assert all("ROBOFRAMEWORK_POLICY_POINTER" not in before[name]["environment"] for name in ("trading", "telegram"))
    after = compose_config(TRADING_FILE, pointed, TRADING_ALLOCATION_FILE, TRADING_POLICY_POINTER_FILE)
    assert _volumes(after["targets"]) == {**_volumes(before["targets"]), "/policy": (str(live), True)}
    assert after["targets"]["environment"] == {
        **before["targets"]["environment"], "ROBOFRAMEWORK_POLICY_POINTER": "/policy"}
    # 매매 컨테이너는 지난달의 묶음을 굳힐 때 다시 배운 정책의 폴더를 읽는다(13.13).
    assert _volumes(after["trading"]) == {**_volumes(before["trading"]), "/policy": (str(live), True)}
    assert after["trading"]["environment"] == {
        **before["trading"]["environment"], "ROBOFRAMEWORK_POLICY_POINTER": "/policy"}
    others = [name for name in before if name not in ("targets", "trading")]
    assert set(after) == set(before) and all(after[name] == before[name] for name in others)

    # 컨테이너 안에서 보이는 자리로 바꿔 목표 서비스의 시작 검사를 부른다. 붙지 않은 자리는 없는 폴더다.
    (live / "current.json").write_text("{}")

    def started(service: dict[str, Any]) -> TargetsServiceSettings:
        volumes = _volumes(service)
        seen = {
            name: volumes[value][0] if value in volumes else str(tmp_path / "not-mounted") if value.startswith("/") else value
            for name, value in service["environment"].items()
        }
        return TargetsServiceSettings.from_env(seen)

    found = started(after["targets"]).allocation
    assert found is not None and (found.pointer, found.allocation_dir) == (live, tmp_path / "allocation")
    for overlays, reason in (
        ((), "ROBOFRAMEWORK_POLICY_POINTER.*policy-pointer.yaml"),
        ((TRADING_ALLOCATION_FILE,), "ROBOFRAMEWORK_POLICY_POINTER.*policy-pointer.yaml"),
        ((TRADING_POLICY_POINTER_FILE,), "ROBOFRAMEWORK_ALLOCATION_DIR"),
    ):
        with pytest.raises(ValueError, match=reason):
            started(compose_config(TRADING_FILE, pointed, *overlays)["targets"])
        # 비었으면 어느 구성을 주어도 3층 없이 앞과 같다.
        if TRADING_POLICY_POINTER_FILE not in overlays:
            assert started(compose_config(TRADING_FILE, env, *overlays)["targets"]).allocation is None


def test_trading_allocation_overlay_mounts_the_allocation_and_model_folders(tmp_path: Path) -> None:
    """13.6절·13.7.1절: 기본 구성은 운용 번호와 첫날만 넘기고(비면 빈 값), 덧붙임 구성이 목표 컨테이너에만
    운용 시도 기록 폴더를 읽기 전용으로, 모델 폴더를 쓰기로 붙인다. 위험 관리·계좌·키는 붙이지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "risk", "telegram"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "risk" / "risk.toml").write_text("")
    for name, file in (("RESEARCH_SETTINGS", "research.json"), ("MARKET_HOLIDAYS", "holidays.json")):
        (tmp_path / file).write_text("{}")
        env[f"ROBOFRAMEWORK_{name}"] = str(tmp_path / file)
    env |= {"TELEGRAM_CHAT_ID": "1", "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    env["ROBOFRAMEWORK_COLLECTION_USER"] = _host_user()

    plain = compose_config(TRADING_FILE, env)["targets"]
    assert plain["environment"]["ROBOFRAMEWORK_ALLOCATION_TRIAL"] == ""
    # 1층의 번호(13.7.3)는 목표 컨테이너에만 넘긴다.
    assert plain["environment"]["ROBOFRAMEWORK_TARGETS_ATTEMPT"] == ""
    fixed = compose_config(TRADING_FILE, {**env, "ROBOFRAMEWORK_TARGETS_ATTEMPT": "33"})
    given = {name: item["environment"].get("ROBOFRAMEWORK_TARGETS_ATTEMPT") for name, item in fixed.items()}
    assert {name: value for name, value in given.items() if value is not None} == {"targets": "33"}
    assert plain["environment"]["ROBOFRAMEWORK_ALLOCATION_START"] == ""
    assert "ROBOFRAMEWORK_TARGETS_MODELS_DIR" not in plain["environment"]
    assert "/allocations" not in _volumes(plain) and "/models" not in _volumes(plain)
    assert plain["mem_limit"] in ("6g", 6 * 1024**3, "6442450944")

    (tmp_path / "models").mkdir()
    allocations = Path(env["ROBOFRAMEWORK_JOURNAL_DIR"]).parent / "allocations"
    allocations.mkdir(exist_ok=True)
    chosen = {**env, "ROBOFRAMEWORK_ALLOCATION_TRIAL": "3", "ROBOFRAMEWORK_TARGETS_MODELS_DIR": str(tmp_path / "models")}
    services = compose_config(TRADING_FILE, chosen, TRADING_ALLOCATION_FILE)
    targets = services["targets"]
    assert targets["environment"]["ROBOFRAMEWORK_ALLOCATION_TRIAL"] == "3"
    assert targets["environment"]["ROBOFRAMEWORK_ALLOCATION_DIR"] == "/allocations"
    assert targets["environment"]["ROBOFRAMEWORK_TARGETS_MODELS_DIR"] == "/models"
    volumes = _volumes(targets)
    assert volumes["/allocations"][1] is True
    assert Path(volumes["/allocations"][0]).resolve() == allocations.resolve()
    assert volumes["/models"] == (str(tmp_path / "models"), False)
    assert not any("SECRET" in name or "KIS" in name or "TELEGRAM" in name or "RISK" in name for name in targets["environment"])
    assert not {"/trading", "/risk", "/telegram"} & set(volumes)
    assert _volumes(services["trading"]) == _volumes(compose_config(TRADING_FILE, chosen)["trading"])

    # 모든 날로 다시 배우는 덧붙임 구성(13.7.4)은 목표 컨테이너에만 두 장부를 읽기 전용으로 붙인다.
    ledgers = {f"ROBOFRAMEWORK_{name}_DIR": str(tmp_path / name) for name in ("CONFIRMATION", "HOLDOUT")}
    for path in ledgers.values():
        Path(path).mkdir()
    # 장부의 폴더가 .env에 있어도 덧붙임 구성을 주지 않으면 앞과 같다.
    before = compose_config(TRADING_FILE, env)
    assert compose_config(TRADING_FILE, {**env, **ledgers, "ROBOFRAMEWORK_TARGETS_FULL_HISTORY": "on"}) == before
    full = compose_config(TRADING_FILE, {**env, **ledgers}, TRADING_FULL_HISTORY_FILE)
    assert _volumes(full["targets"]) == {
        **_volumes(before["targets"]),
        "/layer1-confirmations": (ledgers["ROBOFRAMEWORK_CONFIRMATION_DIR"], True),
        "/holdouts": (ledgers["ROBOFRAMEWORK_HOLDOUT_DIR"], True),
    }
    assert full["targets"]["environment"] == {
        **before["targets"]["environment"], "ROBOFRAMEWORK_TARGETS_FULL_HISTORY": "on",
        "ROBOFRAMEWORK_CONFIRMATION_DIR": "/layer1-confirmations", "ROBOFRAMEWORK_HOLDOUT_DIR": "/holdouts"}
    assert {name: item for name, item in full.items() if name != "targets"} == {
        name: item for name, item in before.items() if name != "targets"}

    moved = tmp_path / "elsewhere"
    moved.mkdir()
    relocated = compose_config(TRADING_FILE, {**chosen, "ROBOFRAMEWORK_ALLOCATION_DIR": str(moved)}, TRADING_ALLOCATION_FILE)
    assert _volumes(relocated["targets"])["/allocations"] == (str(moved), True)


def test_bundle_overlay_gives_the_records_to_the_trading_service_read_only(tmp_path: Path) -> None:
    """13.13절: 기본 구성에는 `.env`에 켜는 값이 있어도 넘어가지 않는다. 덧붙임 구성은 매매 컨테이너에만 시도 기록과 그 옆의
    두 폴더, 세 장부, 견줌의 답, 연구 설정을 읽기 전용으로 붙이고 켠다. 다른 컨테이너와 붙임은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    names = ("targets", "trading", "risk", "telegram", "confirmation", "portfolio_confirmation", "holdout", "bundle_answers")
    for name in names:
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "risk" / "risk.toml").write_text("")
    for name, file in (("RESEARCH_SETTINGS", "research.json"), ("MARKET_HOLIDAYS", "holidays.json")):
        (tmp_path / file).write_text("{}")
        env[f"ROBOFRAMEWORK_{name}"] = str(tmp_path / file)
    env |= {"TELEGRAM_CHAT_ID": "1", "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    env["ROBOFRAMEWORK_COLLECTION_USER"] = _host_user()

    before = compose_config(TRADING_FILE, env)
    assert compose_config(TRADING_FILE, {**env, "ROBOFRAMEWORK_BUNDLE_SETTLE": "on"}) == before
    after = compose_config(TRADING_FILE, env, TRADING_BUNDLE_FILE)
    assert {name: item for name, item in after.items() if name != "trading"} == {
        name: item for name, item in before.items() if name != "trading"}
    journal = Path(env["ROBOFRAMEWORK_JOURNAL_DIR"]).resolve()
    added = {k: v for k, v in _volumes(after["trading"]).items() if k not in _volumes(before["trading"])}
    assert {target: (Path(source).resolve(), is_read_only) for target, (source, is_read_only) in added.items()} == {
        "/research/attempts": (journal, True),
        "/research/allocations": (journal.parent / "allocations", True),
        "/research/policy_tests": (journal.parent / "policy_tests", True),
        "/layer1-confirmations": ((tmp_path / "confirmation").resolve(), True),
        "/layer2-confirmations": ((tmp_path / "portfolio_confirmation").resolve(), True),
        "/holdouts": ((tmp_path / "holdout").resolve(), True),
        "/bundle-answers": ((tmp_path / "bundle_answers").resolve(), True),
        "/research_settings.json": ((tmp_path / "research.json").resolve(), True),
    }
    given = after["trading"]["environment"]
    assert given["ROBOFRAMEWORK_BUNDLE_SETTLE"] == "on"
    new = {name: value for name, value in given.items() if name not in before["trading"]["environment"]}
    # 두 구간 시험은 변수 없이 시도 기록의 옆 폴더로 찾는다.
    assert {value for value in new.values() if value != "on"} == set(added) - {"/research/policy_tests"}


def _live_ledger_env(tmp_path: Path) -> dict[str, str]:
    """매매, 굳히기, 실전 장부의 구성이 요구하는 폴더. 모두 지어낸 것이고 `.env`는 읽지 않는다."""
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "risk", "telegram", "confirmation", "portfolio_confirmation", "holdout",
                 "bundle_answers", "live_ledger", "live_targets"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    for name in ("allocations", "policy_tests", "live-account"):
        (tmp_path / name).mkdir()
    (tmp_path / "risk" / "risk.toml").write_text("")
    settings = ResearchSettings(cost_model=KisCostModel.bankis(), initial_cash=Decimal(10_000_000), calibrated_architectures=())
    (tmp_path / "research.json").write_text(settings.to_json())
    return env | {
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(tmp_path / "research.json"),
        "ROBOFRAMEWORK_LIVE_POLICY_POINTER": str(tmp_path / "live-account"),
        "ROBOFRAMEWORK_COLLECTION_USER": _host_user(),
        "TELEGRAM_CHAT_ID": "1",
        "HOME": os.environ["HOME"],
        "COMPOSE_DISABLE_ENV_FILE": "1",
    }


def test_live_ledger_overlay_mounts_three_folders_read_only(tmp_path: Path) -> None:
    """13.13.1절: 기본 구성과 굳히기 구성에는 `.env`에 실전의 폴더가 있어도 넘어가지 않는다. 덧붙임 구성은 매매 컨테이너에만
    실전의 폴더 셋을 읽기 전용으로 붙이고 그 변수 셋만 더한다. 폴더를 정하지 않으면 구성이 까닭과 함께 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = _live_ledger_env(tmp_path)
    live = {name: value for name, value in env.items() if name.startswith("ROBOFRAMEWORK_LIVE_")}
    before = compose_config(TRADING_FILE, env, TRADING_BUNDLE_FILE)
    assert before == compose_config(TRADING_FILE, env | dict.fromkeys(live, ""), TRADING_BUNDLE_FILE)
    after = compose_config(TRADING_FILE, env, TRADING_BUNDLE_FILE, TRADING_LIVE_LEDGER_FILE)
    old, new = before.pop("trading"), after.pop("trading")
    assert after == before
    folders = {"/live-ledger": "live_ledger", "/live-targets": "live_targets", "/live-policy": "live-account"}
    assert _volumes(new) == _volumes(old) | {target: (str(tmp_path / name), True) for target, name in folders.items()}
    assert new["environment"] == old["environment"] | {
        "ROBOFRAMEWORK_LIVE_LEDGER_DIR": "/live-ledger",
        "ROBOFRAMEWORK_LIVE_TARGETS_DIR": "/live-targets",
        "ROBOFRAMEWORK_LIVE_POLICY_POINTER": "/live-policy",
    }
    files = ("-f", str(TRADING_FILE), "-f", str(TRADING_LIVE_LEDGER_FILE))
    for name in live:
        refused = run_docker("compose", *files, "config", env=env | {name: ""}, check=False)
        assert refused.returncode != 0 and name in refused.stderr


def test_the_trading_container_reads_the_live_ledger_read_only(tmp_path: Path) -> None:
    """13.13.1절: 진짜 컨테이너가 읽기 전용으로 붙은 권한 600의 장부를 잠그고 읽는다. 호스트가 쓰려고 잠근 동안에는 잠그지
    못하고, 쓰지 못하며, 주인이 다르면 실전 없음이 아니라 읽지 못한 것이다. 폴더가 없으면 뜨지 않고 그 자리를 말한다.

    이미지는 만들지 않는다. 있는 시험용 이미지에 지금 코드를 읽기 전용으로 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    if run_docker("image", "inspect", TEST_IMAGES["ROBOFRAMEWORK_COLLECTION_IMAGE"], check=False).returncode != 0:
        pytest.skip("the collection image for tests is not built yet")
    env = _live_ledger_env(tmp_path)
    ledger = tmp_path / "live_ledger"
    at = datetime.fromisoformat("2027-01-04T18:10:00+09:00")
    open_ledger(ledger, at=at)
    bundle = Bundle(experiment_id="made-up", rule="fixed", trial=1, choices=('{"made":"up"}',), setting="{}")
    change = plan_change(ledger, bundle=bundle, first_day=date(2027, 1, 5), pointer="0" * 64, by="command", at=at, month="2026-12")
    enter_change(ledger, change.number, at=at)
    assert {path.stat().st_mode & 0o777 for path in ledger.iterdir()} == {0o600}

    files = [item for path in (TRADING_FILE, TRADING_BUNDLE_FILE, TRADING_LIVE_LEDGER_FILE) for item in ("-f", str(path))]
    project = _project_name()
    code = Path(__file__).resolve().parents[2] / "src"
    check = """
import fcntl, json, os
from pathlib import Path
from roboframework.services.market_days import MarketCalendar
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_sources import month_sources
def tried(action):
    try:
        return action()
    except Exception as error:
        return type(error).__name__ + ": " + str(error)
def lock():
    with open("/live-ledger/bundles.jsonl", "rb") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH | fcntl.LOCK_NB)
    return "locked"
def write(folder):
    return tried(lambda: (Path(folder) / "probe").write_text("x"))
found = {"lock": tried(lock)}
if found["lock"] == "locked" or "Permission" in found["lock"]:
    live = month_sources(AccountPaths(Path("/trading")), MarketCalendar(Path("/market_holidays.json")), os.environ).live
    found["months"] = [tried(lambda: (item := live(month)) and item.experiment_id) for month in ("2026-12", "2027-01")]
    found["written"] = [write(folder) for folder in ("/live-ledger", "/live-targets", "/live-policy")]
    found["append"] = tried(lambda: open("/live-ledger/bundles.jsonl", "ab").close())
print(json.dumps(found))
"""

    def ran(*command: str, options: tuple[str, ...] = (), changed: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return run_docker(
            "compose", *files, "-p", project, "run", "--rm", "--no-deps", "--pull", "never", "--no-TTY", *options,
            "-v", f"{code}:/code:ro", "-e", "PYTHONPATH=/code", "-e", "PYTHONDONTWRITEBYTECODE=1",
            "--entrypoint", "python", "trading", *command, env=env | (changed or {}), check=False)

    def seen(*options: str) -> dict[str, Any]:
        done = ran("-c", check, options=options)
        assert done.returncode == 0, done.stderr
        return json.loads(done.stdout.strip().splitlines()[-1])

    content = {path.name: path.read_bytes() for path in ledger.iterdir()}
    try:
        found = seen()
        assert found["lock"] == "locked" and found["months"] == [None, "made-up"]
        assert all("Read-only file system" in text for text in [*found["written"], found["append"]])
        with open(ledger / "bundles.jsonl", "rb") as writer:
            fcntl.flock(writer, fcntl.LOCK_EX)
            assert seen()["lock"].startswith("BlockingIOError")
        other = seen("--user", "10001:10001")
        assert all(text.startswith("LiveLedgerError: bundles.jsonl cannot be opened") for text in other["months"])
        status = ran("-m", "roboframework.trading", "bundle", "status", "--month", "2026-12")
        assert status.returncode == 0 and json.loads(status.stdout)["month"] == "2026-12", status.stderr
        for name in ("LEDGER_DIR", "TARGETS_DIR", "POLICY_POINTER"):
            gone = tmp_path / "gone" / name
            missing = ran("-c", "pass", changed={f"ROBOFRAMEWORK_LIVE_{name}": str(gone)})
            assert missing.returncode != 0 and str(gone) in missing.stderr and not gone.exists()
    finally:
        run_docker("compose", *files, "-p", project, "down", "--remove-orphans", "--timeout", "10", env=env, check=False)
    assert {path.name: path.read_bytes() for path in ledger.iterdir()} == content


def test_retrain_overlay_lets_the_bot_write_only_the_requests(tmp_path: Path) -> None:
    """14.8절: 기본 구성의 봇에는 `.env`에 값이 있어도 다시 학습의 것이 없다. 덧붙임 구성은 봇에만 다시 학습 폴더를 읽기
    전용으로, 그 안의 `requests/`만 쓰기로 붙인다. 에이전트 창구의 구성과 함께 줄 수 있다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "risk", "telegram", "agents", "retrain"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "risk" / "risk.toml").write_text("")
    for name, file in (("RESEARCH_SETTINGS", "research.json"), ("MARKET_HOLIDAYS", "holidays.json")):
        (tmp_path / file).write_text("{}")
        env[f"ROBOFRAMEWORK_{name}"] = str(tmp_path / file)
    env |= {"TELEGRAM_CHAT_ID": "1", "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    env["ROBOFRAMEWORK_COLLECTION_USER"] = _host_user()

    before = compose_config(TRADING_FILE, env)
    assert compose_config(TRADING_FILE, {**env, "ROBOFRAMEWORK_TELEGRAM_RETRAIN": "on"}) == before
    assert not any("RETRAIN" in name for service in before.values() for name in service["environment"])
    after = compose_config(TRADING_FILE, env, TRADING_RETRAIN_FILE)
    assert {name: item for name, item in after.items() if name != "telegram"} == {
        name: item for name, item in before.items() if name != "telegram"}
    folder = str(tmp_path / "retrain")
    added = {"/retrain": (folder, True), "/retrain/requests": (f"{folder}/requests", False)}
    assert _volumes(after["telegram"]) == {**_volumes(before["telegram"]), **added}
    # 다시 학습의 폴더가 없어도 봇은 뜬다. 봇의 다른 폴더는 앞과 같이 없으면 뜨지 않는다.
    for volume in after["telegram"]["volumes"]:
        assert volume.get("bind", {}).get("create_host_path", True) == (volume["target"] in added)
    assert after["telegram"]["environment"] == {
        **before["telegram"]["environment"], "ROBOFRAMEWORK_TELEGRAM_RETRAIN": "on",
        "ROBOFRAMEWORK_RETRAIN_DIR": "/retrain", "ROBOFRAMEWORK_RETRAIN_SWAP": "off"}
    both = compose_config(TRADING_FILE, {**env, "ROBOFRAMEWORK_RETRAIN_SWAP": "auto"}, TRADING_AGENTS_FILE, TRADING_RETRAIN_FILE)
    assert added.items() <= _volumes(both["telegram"]).items() and "/agents" in _volumes(both["telegram"])
    assert both["telegram"]["environment"]["ROBOFRAMEWORK_RETRAIN_SWAP"] == "auto"


def test_agents_overlay_mounts_the_agents_folder_on_the_bot_only(tmp_path: Path) -> None:
    """14.7절: 기본 구성의 봇에는 에이전트 폴더와 켜는 값이 없다. 덧붙임 구성이 봇에만 에이전트 폴더를
    읽기 전용으로, 그 안의 `control/`만 쓰기로 붙이고 켜는 값을 넘기며, 목표와 매매 컨테이너와 봇의 다른 붙임은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "risk", "telegram", "agents"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "risk" / "risk.toml").write_text("")
    for name, file in (("RESEARCH_SETTINGS", "research.json"), ("MARKET_HOLIDAYS", "holidays.json")):
        (tmp_path / file).write_text("{}")
        env[f"ROBOFRAMEWORK_{name}"] = str(tmp_path / file)
    env |= {"TELEGRAM_CHAT_ID": "1", "HOME": str(tmp_path / "home"), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": ""}
    env["ROBOFRAMEWORK_COLLECTION_USER"] = _host_user()

    # .env에 에이전트 폴더와 켜는 값이 있어도 기본 구성의 봇에는 넘어가지 않는다.
    plain = compose_config(TRADING_FILE, {**env, "ROBOFRAMEWORK_TELEGRAM_AGENTS": "on"})
    for service in plain.values():
        assert "/agents" not in _volumes(service)
        assert not any("AGENTS" in name for name in service["environment"])

    services = compose_config(TRADING_FILE, env, TRADING_AGENTS_FILE)
    telegram = services["telegram"]
    folder = env["ROBOFRAMEWORK_AGENTS_DIR"]
    assert _volumes(telegram) == {
        **_volumes(plain["telegram"]), "/agents": (folder, True), "/agents/control": (f"{folder}/control", False)}
    # 없는 폴더를 Docker가 root의 것으로 만들지 않는다.
    mounts = {volume["target"]: volume for volume in telegram["volumes"]}
    for target in ("/agents", "/agents/control"):
        assert not mounts[target].get("bind", {}).get("create_host_path", False)
    assert telegram["environment"] == {
        **plain["telegram"]["environment"],
        "ROBOFRAMEWORK_TELEGRAM_AGENTS": "on",
        "ROBOFRAMEWORK_AGENTS_DIR": "/agents",
    }
    for name in ("targets", "trading"):
        assert _volumes(services[name]) == _volumes(plain[name])
        assert services[name]["environment"] == plain[name]["environment"]

    # 확인 장부의 폴더는 덧붙임 구성을 더 주었을 때만, 봇에만 읽기 전용으로 붙는다.
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    env["ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR"] = str(ledger)
    assert compose_config(TRADING_FILE, env, TRADING_AGENTS_FILE) == services
    joined = compose_config(TRADING_FILE, env, TRADING_AGENTS_FILE, TRADING_CONFIRMATIONS_FILE)
    assert _volumes(joined["telegram"]) == {**_volumes(telegram), "/confirmations": (str(ledger), True)}
    assert joined["telegram"]["environment"] == {
        **telegram["environment"], "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR": "/confirmations"}
    assert [joined[name] for name in ("targets", "trading")] == [services[name] for name in ("targets", "trading")]


def _feedback_env(tmp_path: Path) -> dict[str, str]:
    """매매 구성과 피드백 덧붙임 구성이 요구하는 폴더. 텔레그램 폴더의 보낼 함과 답 파일에는 표시 파일을 둔다."""
    env = {k: v for k, v in _folders(tmp_path).items() if not k.startswith("KIS_")}
    for name in ("targets", "trading", "risk", "telegram", "llm"):
        (tmp_path / name).mkdir()
        env[f"ROBOFRAMEWORK_{name.upper()}_DIR"] = str(tmp_path / name)
    (tmp_path / "risk" / "risk.toml").write_text("")
    for name, file in (("RESEARCH_SETTINGS", "research.json"), ("MARKET_HOLIDAYS", "holidays.json")):
        (tmp_path / file).write_text("{}")
        env[f"ROBOFRAMEWORK_{name}"] = str(tmp_path / file)
    telegram = tmp_path / "telegram"
    for folder in ("outbox", "answers", "feedback/context", "feedback/inbox", "feedback/interpreted",
                   "feedback/held", "feedback/closed", "feedback/sent", "feedback/done"):
        (telegram / folder).mkdir(parents=True)
        (telegram / folder / "marker.json").write_text("{}")
    home = tmp_path / "home"
    (home / ".config/roboframework").mkdir(parents=True)
    (home / ".local/share/roboframework").mkdir(parents=True)
    (home / ".config/roboframework/secrets.key").write_text("not a key")
    (home / ".local/share/roboframework/secrets-feedback.json").write_text("{}")
    env |= {"TELEGRAM_CHAT_ID": "1", "HOME": str(home), "XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "",
            "TELEGRAM_BOT_TOKEN": "fake-token", "KIS_PAPER_APP_KEY": "fake-key", "KIS_PAPER_APP_SECRET": "fake",
            "ROBOFRAMEWORK_COLLECTION_USER": _host_user()}
    return env


def test_feedback_overlay_mounts_only_the_feedback_folders_and_its_key(tmp_path: Path) -> None:
    """F7(13.12절): 피드백 컨테이너는 덧붙임 구성을 줄 때만 있고(처음은 끔), context·inbox는 읽기 전용, interpreted와
    LLM 폴더만 쓰기, 키는 피드백용 저장 파일뿐이다. 보낼 함·답 파일·계좌·위험 관리·목표·데이터 폴더, 증권사 키와
    텔레그램 토큰이 없다. 다른 세 서비스는 덧붙여도 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = _feedback_env(tmp_path)
    plain = compose_config(TRADING_FILE, env, TRADING_SECRETS_FILE)
    assert "feedback" not in plain
    services = compose_config(TRADING_FILE, env, TRADING_SECRETS_FILE, TRADING_FEEDBACK_FILE)
    assert set(services) == {"targets", "trading", "telegram", "feedback"}
    for name in ("targets", "trading", "telegram"):
        assert _volumes(services[name]) == _volumes(plain[name])
        assert services[name]["environment"] == plain[name]["environment"]
    feedback = services["feedback"]
    telegram = env["ROBOFRAMEWORK_TELEGRAM_DIR"]
    assert _volumes(feedback) == {
        "/feedback/context": (f"{telegram}/feedback/context", True),
        "/feedback/inbox": (f"{telegram}/feedback/inbox", True),
        "/feedback/interpreted": (f"{telegram}/feedback/interpreted", False),
        "/llm": (env["ROBOFRAMEWORK_LLM_DIR"], False),
        SECRET_PATHS["ROBOFRAMEWORK_SECRETS_KEY_FILE"]: (str(tmp_path / "home/.config/roboframework/secrets.key"), True),
        SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]: (
            str(tmp_path / "home/.local/share/roboframework/secrets-feedback.json"), True),
    }
    sources = [item["source"] for item in feedback["volumes"]]
    for hidden in ("trading", "risk", "targets", "data", "journal"):
        assert all(not source.startswith(env[f"ROBOFRAMEWORK_{hidden.upper()}_DIR"]) for source in sources)
    assert telegram not in sources  # 텔레그램 폴더 전체(보낼 함, 답 파일)는 붙이지 않는다
    assert feedback["environment"] == {
        "ROBOFRAMEWORK_HEARTBEAT_INTERVAL": "10",
        "ROBOFRAMEWORK_FEEDBACK_DIR": "/feedback",
        "ROBOFRAMEWORK_LLM_DIR": "/llm",
        **SECRET_PATHS,
    }
    assert feedback["entrypoint"] == ["python", "-m", "roboframework.feedback"]
    assert feedback["command"] == ["run"]
    assert feedback["healthcheck"]["test"] == ["CMD", "python", "-m", "roboframework.feedback", "healthcheck"]
    assert feedback["image"] == TEST_IMAGES["ROBOFRAMEWORK_COLLECTION_IMAGE"]
    assert feedback["read_only"] is True and feedback["user"] == _host_user()
    assert feedback["cap_drop"] == ["ALL"] and "deploy" not in feedback
    moved = compose_config(TRADING_FILE, {**env, "ROBOFRAMEWORK_FEEDBACK_SECRETS_FILE": str(tmp_path / "f.json")},
                           TRADING_SECRETS_FILE, TRADING_FEEDBACK_FILE)
    assert _volumes(moved["feedback"])[SECRET_PATHS["ROBOFRAMEWORK_SECRETS_FILE"]][0] == str(tmp_path / "f.json")


def test_feedback_container_sees_only_its_folders_and_no_broker_or_bot_keys(tmp_path: Path) -> None:
    """F7(13.12절): 진짜 컨테이너 안에서 보낼 함·답 파일·봇 표시·계좌·위험 관리·목표 폴더가 보이지 않고,
    context·inbox는 쓸 수 없고 interpreted만 쓸 수 있으며, 환경에 증권사 키와 텔레그램 토큰이 없다. LLM은 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    env = _feedback_env(tmp_path)
    files = ["-f", str(TRADING_FILE), "-f", str(TRADING_SECRETS_FILE), "-f", str(TRADING_FEEDBACK_FILE)]
    name = _project_name()
    check = (
        "import os, json, pathlib\n"
        "def writable(p):\n"
        "    try:\n"
        "        (pathlib.Path(p) / 'probe.json').write_text('{}'); return True\n"
        "    except OSError:\n"
        "        return False\n"
        "root = pathlib.Path('/')\n"
        "print(json.dumps({'root': sorted(x.name for x in root.iterdir()),"
        " 'feedback': sorted(x.name for x in pathlib.Path('/feedback').iterdir()),"
        " 'env': sorted(os.environ), 'context': writable('/feedback/context'),"
        " 'inbox': writable('/feedback/inbox'), 'interpreted': writable('/feedback/interpreted')}))\n"
    )
    try:
        run_docker("compose", *files, "-p", name, "build", "feedback", env=env)
        done = run_docker("compose", *files, "-p", name, "run", "--rm", "--no-deps", "--pull", "never", "--entrypoint", "python",
                          "feedback", "-c", check, env=env)
    finally:
        run_docker("compose", *files, "-p", name, "down", "--remove-orphans", "--timeout", "10", env=env,
                   check=False)
    seen = json.loads(done.stdout.strip().splitlines()[-1])
    assert seen["feedback"] == ["context", "inbox", "interpreted"]
    assert not {"telegram", "trading", "risk", "targets", "data", "journal"} & set(seen["root"])
    assert not any(name.startswith(("KIS_", "TELEGRAM_")) for name in seen["env"])
    assert seen["context"] is False and seen["inbox"] is False and seen["interpreted"] is True
    assert (tmp_path / "telegram/feedback/interpreted/probe.json").exists()
    assert not (tmp_path / "telegram/outbox/probe.json").exists()
