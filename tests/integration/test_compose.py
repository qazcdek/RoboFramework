"""학습·추론 Compose 구성의 컨테이너 통합 테스트.

@doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
"""

import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

COMPOSE_FILE = Path(__file__).resolve().parents[2] / "deploy" / "compose.yaml"
COLLECTION_FILE = COMPOSE_FILE.with_name("compose.collection.yaml")
SERVICES = ("training", "inference")
NON_ROOT_USER = "10001:10001"
HEARTBEAT_INTERVAL = "1"
COMMAND_TIMEOUT = 600
RESTART_TIMEOUT = 60.0


def run_docker(*args: str, env: dict[str, str] | None = None, check: bool = True) -> str:
    """`docker` 명령을 실행하고 표준 출력을 돌려준다. 실패하면 표준 오류를 담아 테스트를 실패시킨다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    docker = shutil.which("docker")
    if docker is None:
        pytest.fail("ROBOFRAMEWORK_DOCKER_TESTS=1 but the docker command is not available")
    result = subprocess.run(
        [docker, *args],
        capture_output=True,
        text=True,
        env=env,
        timeout=COMMAND_TIMEOUT,
        check=False,
    )
    if check and result.returncode != 0:
        pytest.fail(
            f"docker {' '.join(args)} exited {result.returncode}\n"
            f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
        )
    return result.stdout


class ComposeProject:
    """테스트 전용 이름으로 띄운 Compose 프로젝트 하나.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """

    def __init__(self, name: str) -> None:
        self.name = name
        self.env = {**os.environ, "ROBOFRAMEWORK_HEARTBEAT_INTERVAL": HEARTBEAT_INTERVAL}

    def compose(self, *args: str, check: bool = True) -> str:
        """이 프로젝트에 `docker compose` 명령을 실행한다."""
        return run_docker(
            "compose", "-f", str(COMPOSE_FILE), "-p", self.name, *args, env=self.env, check=check
        )

    def inspect(self, service: str) -> dict[str, Any]:
        """서비스 컨테이너의 `docker inspect` 결과를 돌려준다."""
        container_id = self.compose("ps", "--all", "--quiet", service).strip()
        assert container_id, f"no container for service {service}"
        return json.loads(run_docker("inspect", container_id))[0]


@pytest.fixture(scope="module")
def compose_project() -> Iterator[ComposeProject]:
    """이미지를 만들고 두 서비스를 healthy까지 띄운 뒤, 끝나면 컨테이너와 네트워크를 지운다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    project = ComposeProject(f"roboframework-it-{uuid.uuid4().hex[:8]}")
    try:
        project.compose("up", "--build", "--detach", "--wait", "--wait-timeout", "180")
        yield project
    finally:
        project.compose("down", "--remove-orphans", "--timeout", "10", check=False)


def _is_healthy(container: dict[str, Any]) -> bool:
    state = container["State"]
    return state["Running"] and state.get("Health", {}).get("Status") == "healthy"


def test_compose_config_has_no_keys_gpu_or_ports() -> None:
    """4절: 키·GPU·포트 없이 재시작 정책과 root가 아닌 사용자로 구성된다.

    @doc: knowledge/semantic/design/Deploy.md#4-compose-구성
    """
    config = json.loads(run_docker("compose", "-f", str(COMPOSE_FILE), "config", "--format", "json"))

    assert set(config["services"]) == set(SERVICES)
    for name, service in config["services"].items():
        assert service["command"] == ["run", name]
        assert service["restart"] == "unless-stopped"
        assert service["init"] is True
        assert service["user"] == NON_ROOT_USER
        assert set(service.get("environment", {})) == {"ROBOFRAMEWORK_HEARTBEAT_INTERVAL"}
        for absent in ("env_file", "secrets", "ports", "volumes", "deploy", "devices"):
            assert absent not in service, f"{name} must not have {absent}"


def test_collection_config_mounts_data_and_takes_keys(tmp_path: Path) -> None:
    """4.1절: 수집 서비스만 데이터 폴더와 키를 받고 나머지 제한은 같다. 띄우지는 않는다.

    @doc: knowledge/semantic/design/Deploy.md#41-수집-서비스
    """
    env = {
        **os.environ,
        "ROBOFRAMEWORK_DATA_DIR": str(tmp_path),
        "KIS_APP_KEY": "test-key",
        "KIS_APP_SECRET": "test-secret",
    }
    output = run_docker(
        "compose", "-f", str(COLLECTION_FILE), "config", "--format", "json", env=env
    )
    services = json.loads(output)["services"]

    assert set(services) == {"collection"}
    service = services["collection"]
    assert service["command"] == ["run", "collection"]
    assert service["user"] == NON_ROOT_USER
    assert service["read_only"] is True
    assert service["restart"] == "unless-stopped"
    assert service["environment"]["ROBOFRAMEWORK_DATA_DIR"] == "/data"
    assert service["environment"]["KIS_APP_KEY"] == "test-key"
    assert [(item["source"], item["target"]) for item in service["volumes"]] == [
        (str(tmp_path), "/data")
    ]


def test_services_run_healthy_as_non_root(compose_project: ComposeProject) -> None:
    """두 서비스가 root가 아닌 사용자로 healthy가 되고 시작 로그를 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#72-컨테이너-통합-테스트
    """
    for service in SERVICES:
        container = compose_project.inspect(service)

        assert _is_healthy(container), container["State"]
        assert container["Config"]["User"] == NON_ROOT_USER
        assert compose_project.compose("exec", "-T", service, "id", "-u").strip() == "10001"
        logs = compose_project.compose("logs", "--no-color", service)
        assert f"{service} service started: idle" in logs
        assert f"{service} service alive" in logs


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
    logs = compose_project.compose("logs", "--no-color", "training")
    assert logs.count("training service started: idle") >= 2

    inference_after = compose_project.inspect("inference")
    assert inference_after["RestartCount"] == inference_before["RestartCount"]
    assert inference_after["State"]["StartedAt"] == inference_before["State"]["StartedAt"]
    assert _is_healthy(inference_after)
