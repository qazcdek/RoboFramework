"""정지가 닿는지 보기(Deploy.md 17.5)를 진짜 docker로 본다. `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다.

있는 로컬 이미지를 번호로, 네트워크 없이 띄우고 자기 컨테이너만 지운다. 매매 컨테이너의 이름표는 쓰지 않는다.
쓰면 도는 앱의 확인이 이 컨테이너를 매매 컨테이너로 본다. 대신 찾을 때의 이름표만 바꿔 부른다.

@doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
"""

import os
import subprocess
import uuid
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import pytest

from roboframework.isolation import SANDBOX_IMAGE, image_id
from roboframework.services.engine_api import ApiPlan, plan_api, run_docker

IMAGE = os.environ.get("ROBOFRAMEWORK_SANDBOX_TEST_IMAGE", SANDBOX_IMAGE)
Start = Callable[..., str]


@pytest.fixture
def label() -> str:
    """이번 시험만의 이름표.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    return f"reach-test-{uuid.uuid4().hex[:8]}=1"


@pytest.fixture
def folders(tmp_path: Path) -> Path:
    """지어낸 계좌 폴더와 위험 관리 폴더.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    (tmp_path / "trading").mkdir()
    (tmp_path / "risk" / "sub").mkdir(parents=True)
    (tmp_path / "risk" / "risk.toml").write_text('halt_file = "sub/HALT"\n')
    return tmp_path


@pytest.fixture
def start(folders: Path, label: str) -> Iterator[Start]:
    """매매 컨테이너처럼 붙인 컨테이너를 띄우고 끝나면 그것만 지운다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    made: list[str] = []

    def run(*extra: str, user: str = f"{os.getuid()}:{os.getgid()}") -> str:
        command = [
            "docker", "run", "--detach", "--pull", "never", "--network", "none", "--label", label, "--user", user,
            "--mount", f"type=bind,source={folders / 'trading'},target=/trading",
            "--mount", f"type=bind,source={folders / 'risk'},target=/risk",
            "--env", "ROBOFRAMEWORK_TRADING_DIR=/trading", "--env", "ROBOFRAMEWORK_RISK_SETTINGS=/risk/risk.toml",
            *extra, "--entrypoint", "sleep", image_id(IMAGE), "120",
        ]  # fmt: skip
        done = subprocess.run(command, capture_output=True, text=True, timeout=60, check=True)
        made.append(done.stdout.strip())
        return made[-1]

    yield run
    for number in made:
        subprocess.run(["docker", "rm", "--force", number], capture_output=True, timeout=60, check=False)


def _plan(folders: Path, label: str) -> ApiPlan:
    def docker(args: Sequence[str]) -> subprocess.CompletedProcess[str]:
        if args[:2] == ["container", "ls"]:
            args = ["container", "ls", "--all", "--quiet", "--no-trunc", "--filter", f"label={label}"]
        return run_docker(args)

    values = {"ROBOFRAMEWORK_TRADING_DIR": str(folders / "trading"), "ROBOFRAMEWORK_RISK_DIR": str(folders / "risk")}
    return plan_api(values, {}, home=folders, docker=docker)


def test_a_right_container_reaches_and_a_replaced_folder_does_not(folders: Path, label: str, start: Start) -> None:
    """바른 컨테이너는 도는 때도 잠시 멈춘 때도 yes다. 폴더를 옮기고 새로 만들면 경로가 같아도 no다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    number = start()
    plan = _plan(folders, label)
    assert (plan.stop_reach, plan.container, plan.problems) == ("yes", "running", [])
    (folders / "risk" / "sub" / "HALT").write_text("")
    assert _plan(folders, label).stop_reach == "yes"
    subprocess.run(["docker", "pause", number], capture_output=True, timeout=30, check=True)
    assert _plan(folders, label).stop_reach == "yes"
    (folders / "risk").rename(folders / "moved")
    (folders / "risk" / "sub").mkdir(parents=True)
    (folders / "risk" / "risk.toml").write_text('halt_file = "sub/HALT"\n')
    plan = _plan(folders, label)
    assert plan.stop_reach == "no" and plan.findings == {"folder_replaced": "no"}
    subprocess.run(["docker", "unpause", number], capture_output=True, timeout=30, check=True)


def test_a_tmpfs_over_the_stop_file_does_not_reach(folders: Path, label: str, start: Start) -> None:
    """정지 파일의 폴더를 tmpfs로 덮으면 no다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    start("--tmpfs", "/risk/sub")
    assert _plan(folders, label).findings == {"halt_shadowed": "no"}


@pytest.mark.skipif(os.geteuid() == 0, reason="root는 권한 없음을 볼 수 없다")
def test_a_container_of_another_user_is_unknown(folders: Path, label: str, start: Start) -> None:
    """다른 사용자의 컨테이너는 볼 권한이 없어 unknown이다.

    @doc: knowledge/semantic/design/Deploy.md#175-정지가-매매에-닿는지-끝까지-보기
    """
    start(user="10001:10001")
    plan = _plan(folders, label)
    assert plan.container == "unverified" and plan.findings == {"mounts_unreadable": "unknown"}
