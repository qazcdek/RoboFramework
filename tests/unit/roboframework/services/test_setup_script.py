"""환경 확인 스크립트의 테스트. 명령과 시스템 파일이 모두 가짜라 이 컴퓨터를 바꾸지 않는다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import errno
import json
import os
import pty
import shutil
import subprocess
from pathlib import Path

import pytest

from roboframework.secrets import SecretPaths, SecretStore

REPO = Path(__file__).resolve().parents[4]
SCRIPT = REPO / "deploy" / "setup.sh"
# 글을 다루기만 하는 명령은 진짜를 쓴다. 나머지는 가짜가 없으면 없는 명령이다.
REAL_TOOLS = "awk bash cat chmod cp date df dirname grep head mkdir mv readlink rm sed stat tail tr".split()
SECRETS = {
    "KIS_APP_KEY": "app-key-value",
    "KIS_APP_SECRET": "app-secret-value",
    "DATA_GO_KR_API_KEY": "portal-key-value",
    "DART_API_KEY": "dart-key-value",
}


class Computer:
    """가짜 명령과 파일로 만든 컴퓨터 하나.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, folder: Path) -> None:
        self.bin, self.root, self.home = folder / "bin", folder / "root", folder / "home"
        self.data_dir = folder / "data"
        self.repo = folder / "repo"
        self.calls = folder / "calls"
        self.code: int | None = None
        self.state_file = self.home / ".local/state/roboframework/setup-install.log"
        for path in (self.bin, self.root, self.home, self.data_dir, self.repo / "deploy"):
            path.mkdir(parents=True)
        for name in REAL_TOOLS:
            found = shutil.which(name)
            assert found is not None, name
            (self.bin / name).symlink_to(found)
        shutil.copy(SCRIPT, self.repo / "deploy")
        for name in ("pyproject.toml", "uv.lock"):
            (self.repo / name).touch()
        self.env_file = self.repo / ".env"
        self.write_env({"ROBOFRAMEWORK_DATA_DIR": str(self.data_dir), **SECRETS})
        self.command("id", 'case "$1" in -u) echo 1000 ;; -un) echo me ;; *) echo me sudo ;; esac')
        self.command("sudo", "exit 99")
        self.command("curl", "printf 200")

    def command(self, name: str, body: str) -> None:
        """부른 것을 적고 body를 하는 가짜 명령을 둔다."""
        path = self.bin / name
        path.write_text(f'#!/bin/bash\necho "{name} $*" >> "{self.calls}"\n{body}\n')
        path.chmod(0o755)

    def file(self, name: str, content: str) -> None:
        """시스템 파일을 둔다."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)

    def write_env(self, values: dict[str, str]) -> None:
        """주인만 읽을 수 있는 환경 변수 파일을 쓴다."""
        self.env_file.write_text("".join(f"{name}={value}\n" for name, value in values.items()))
        self.env_file.chmod(0o600)

    def run(self, *args: str, script: Path | None = None) -> subprocess.CompletedProcess[str]:
        """스크립트를 이 컴퓨터에서 돌린다."""
        return subprocess.run(
            ["/bin/bash", str(script or self.repo / "deploy" / "setup.sh"), *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=self.environment(),
        )

    def environment(self) -> dict[str, str]:
        """스크립트에 주는 환경 변수."""
        return {
            "PATH": str(self.bin),
            "HOME": str(self.home),
            "ROBOFRAMEWORK_SETUP_ROOT": str(self.root),
            "LANG": os.environ.get("LANG", "C.UTF-8"),
        }

    def run_on_terminal(self, answer: str, *args: str) -> str:
        """표준 입력과 출력이 의사 터미널인 채로 돌리고 answer를 입력한다. 화면에 나온 글을 준다."""
        leader, follower = pty.openpty()
        process = subprocess.Popen(
            ["/bin/bash", str(self.repo / "deploy" / "setup.sh"), *args],
            stdin=follower,
            stdout=follower,
            stderr=follower,
            env=self.environment(),
        )
        os.close(follower)
        os.write(leader, answer.encode() + b"\n")
        screen = b""
        while True:
            try:
                chunk = os.read(leader, 4096)
            except OSError as error:
                if error.errno != errno.EIO:
                    raise
                break
            if not chunk:
                break
            screen += chunk
        os.close(leader)
        self.code = process.wait(timeout=60)
        return screen.decode()

    def check(self, *args: str) -> dict[str, object]:
        """JSON 결과. checks와 steps는 이름으로 찾게 바꾼다."""
        result = self.run("--json", *args)
        assert result.stderr == ""
        found = json.loads(result.stdout)
        found["code"] = result.returncode
        found["checks"] = {item["id"]: item for item in found["checks"]}
        found["status"] = {name: item["status"] for name, item in found["checks"].items()}
        found["order"] = [item["id"] for item in found["steps"]]
        found["steps"] = {item["id"]: item for item in found["steps"]}
        return found


@pytest.fixture
def ubuntu(tmp_path: Path) -> Computer:
    """NVIDIA GPU는 있고 아무것도 깔지 않은 Ubuntu 24.04.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    computer = Computer(tmp_path)
    computer.command("uname", 'if [ "$1" = -m ]; then echo x86_64; else echo Linux; fi')
    computer.command("dpkg-query", "exit 1")
    computer.command("systemctl", "exit 1")
    _recommend(computer, "nvidia-driver-595-open")
    computer.file("etc/os-release", 'ID=ubuntu\nVERSION_ID="24.04"\nVERSION_CODENAME=noble\n')
    computer.file("sys/bus/pci/devices/0000:01:00.0/vendor", "0x10de\n")
    computer.file("sys/bus/pci/devices/0000:01:00.0/class", "0x030000\n")
    return computer


def _recommend(computer: Computer, driver: str) -> None:
    other = "driver   : nvidia-driver-570 - distro non-free"
    lines = f"{other}\ndriver   : {driver} - distro recommended"
    computer.command("ubuntu-drivers", f"echo '{lines}'")


def _install_all(computer: Computer, gpu: str = "NVIDIA GeForce RTX 4090, 595.71.05, 8.9") -> None:
    computer.command("nvidia-smi", f"echo '{gpu}'")
    computer.command(
        "docker",
        'case "$1 $2" in "--version "*) echo "Docker version 29.1.0, build x" ;; '
        '"compose version") echo 5.0.1 ;; esac',
    )
    computer.command("systemctl", "exit 0")
    computer.command("nvidia-ctk", "echo 'NVIDIA Container Toolkit CLI version 1.20.3'")
    computer.file("etc/docker/daemon.json", '{"runtimes": {"nvidia": "nvidia-container-runtime"}}')
    computer.command("uv", "echo 'uv 0.13.17'")
    _install_rust(computer)
    _free_disk(computer, 100)
    owner = computer.data_dir.stat()
    computer.write_env(
        {
            "ROBOFRAMEWORK_DATA_DIR": str(computer.data_dir),
            "ROBOFRAMEWORK_COLLECTION_USER": f"{owner.st_uid}:{owner.st_gid}",
            **SECRETS,
        }
    )


def _free_disk(computer: Computer, gigabytes: int) -> None:
    """이 컴퓨터의 실제 남은 공간과 상관없이 df가 gigabytes만큼 남았다고 답하게 한다."""
    # 진짜 df를 가리키는 링크를 먼저 지운다. 그대로 쓰면 링크를 따라가 진짜 파일을 덮는다.
    (computer.bin / "df").unlink()
    kilobytes = gigabytes * 1024 * 1024
    computer.command(
        "df", f"echo 'Filesystem 1024-blocks Used Available Capacity Mounted'; "
        f"echo 'fake {kilobytes * 2} {kilobytes} {kilobytes} 50% /'"
    )


def _install_rust(computer: Computer, version: str = "1.92.0", folder: Path | None = None) -> None:
    """C 링커와 rustup으로 깐 Rust를 둔다. folder를 주면 rustc와 cargo를 거기에 둔다."""
    computer.command("cc", "echo 'cc (Ubuntu 13.3.0) 13.3.0'")
    computer.command("xcode-select", "echo /Library/Developer/CommandLineTools")
    for name, body in (("rustc", f"echo 'rustc {version} (abc 2026-01-01)'"), ("cargo", "echo cargo")):
        computer.command(name, body)
        if folder is not None:
            folder.mkdir(parents=True, exist_ok=True)
            (computer.bin / name).rename(folder / name)


def test_new_ubuntu_shows_every_step_and_changes_nothing(ubuntu: Computer) -> None:
    """빈 컴퓨터면 설치할 것을 차례대로 보이고, 드라이버는 맨 나중이며, sudo를 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    before = sorted(path for path in ubuntu.home.parent.rglob("*") if path != ubuntu.calls)

    found = ubuntu.check()
    text = ubuntu.run()

    assert (found["code"], found["ready"], found["platform"]) == (1, False, "ubuntu")
    order = "docker docker_access docker_boot toolkit linker rust uv engine driver"
    assert found["order"] == order.split()
    assert "Suites: noble" in "\n".join(found["steps"]["docker"]["commands"])
    assert found["steps"]["docker"]["needs_admin"] and not found["steps"]["uv"]["needs_admin"]
    assert found["steps"]["engine"]["commands"] == ["uv sync --locked --extra cnn --extra trees"]
    assert found["steps"]["driver"]["commands"] == ["sudo ubuntu-drivers install"]
    for step in found["steps"].values():
        assert all(command in text.stdout for command in step["commands"])
    assert "sudo" not in {line.split()[0] for line in ubuntu.calls.read_text().splitlines()}
    after = sorted(path for path in ubuntu.home.parent.rglob("*") if path != ubuntu.calls)
    assert after == before


def test_finished_ubuntu_is_ready(ubuntu: Computer) -> None:
    """모두 되었으면 0으로 끝나고 남은 단계가 없다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    _install_all(ubuntu)

    found = ubuntu.check()

    assert found["ready"] and found["code"] == 0 and found["steps"] == {}
    assert set(found["status"].values()) == {"ok", "skipped"}
    assert "모두 준비되었다" in ubuntu.run().stdout


@pytest.mark.parametrize(
    ("gpu", "statuses", "extras"),
    [
        ("RTX 3060, 570.10, 8.6", ("ok", "action", "skipped"), "--extra cnn "),
        ("RTX 3060, 580.65.06, 8.6", ("ok", "ok", "ok"), "--extra cnn "),
        ("GTX 1080, 580.65.06, 6.1", ("warning", "ok", "skipped"), "--extra cnn-cpu "),
    ],
)
def test_working_driver_is_never_replaced(
    ubuntu: Computer, gpu: str, statuses: tuple[str, ...], extras: str
) -> None:
    """되는 드라이버는 낮아도 설치 단계를 내지 않고, 옛 GPU에는 CPU 묶음을 고른다.

    @doc: knowledge/semantic/design/Deploy.md#92-드라이버
    """
    _install_all(ubuntu, gpu)

    found = ubuntu.check()

    names = ("gpu", "driver", "gpu_container")
    assert tuple(found["status"][name] for name in names) == statuses
    assert "driver" not in found["steps"]
    assert extras in found["checks"]["engine"]["detail"] + " "


def test_driver_is_not_offered_when_it_cannot_help(ubuntu: Computer) -> None:
    """권하는 판이 낮거나, 깔려 있는데 안 되면 설치를 권하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#92-드라이버
    """
    _recommend(ubuntu, "nvidia-driver-570")
    found = ubuntu.check()
    assert found["status"]["driver"] == "action" and "driver" not in found["steps"]

    _recommend(ubuntu, "nvidia-driver-595-open")
    ubuntu.command("dpkg-query", "echo 'install ok installed nvidia-driver-595-open'")
    found = ubuntu.check()
    assert found["status"]["driver"] == "action" and "driver" not in found["steps"]
    assert "다시 켠다" in found["checks"]["driver"]["action"]


@pytest.mark.parametrize(
    "package",
    [
        "install ok installed nvidia-headless-570-server",
        "hold ok installed nvidia-driver-595-open",
        "hold ok installed linux-modules-nvidia-595-generic",
    ],
)
def test_installed_driver_is_recognized_by_any_package(ubuntu: Computer, package: str) -> None:
    """서버용 이름이나 판을 묶어 둔 패키지도 깔린 것으로 보고, 지운 것은 아니다.

    @doc: knowledge/semantic/design/Deploy.md#92-드라이버
    """
    ubuntu.command("dpkg-query", f"echo '{package}'; exit 1")
    assert "driver" not in ubuntu.check()["steps"]

    ubuntu.command("dpkg-query", "echo 'deinstall ok config-files nvidia-driver-570'")
    assert "driver" in ubuntu.check()["steps"]


def test_failing_nvidia_smi_means_an_installed_driver(ubuntu: Computer) -> None:
    """nvidia-smi가 있는데 실패하면 패키지를 찾지 못해도 설치 명령을 주지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#92-드라이버
    """
    ubuntu.command("nvidia-smi", "echo 'NVIDIA-SMI has failed'; exit 9")

    found = ubuntu.check()

    assert found["status"]["driver"] == "action" and "driver" not in found["steps"]


def test_packages_that_conflict_with_docker_are_named(ubuntu: Computer) -> None:
    """docker 명령 없이 부딪치는 패키지만 있으면 설치 명령 앞에 이름을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    assert ubuntu.check()["steps"]["docker"]["warning"] == ""

    ubuntu.command(
        "dpkg-query",
        'case "$*" in *containerd*) printf "install ok installed %s\\n" containerd runc ;; esac',
    )

    assert "containerd, runc" in ubuntu.check()["steps"]["docker"]["warning"]


def test_checking_the_engine_downloads_no_python(ubuntu: Computer) -> None:
    """라이브러리를 확인할 때 uv가 Python을 내려받지 못하게 한다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    ubuntu.command("uv", '[ "$1" != sync ] || [ "$UV_PYTHON_DOWNLOADS" = never ]')
    _install_rust(ubuntu)

    assert ubuntu.check()["status"]["engine"] == "ok"


def test_secure_boot_is_told_before_the_driver(ubuntu: Computer) -> None:
    """Secure Boot가 켜져 있으면 드라이버 단계에 다시 켤 때 할 일을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#92-드라이버
    """
    assert "Enroll MOK" not in ubuntu.check()["steps"]["driver"]["warning"]

    ubuntu.file("sys/firmware/efi/fw_platform_size", "64")
    ubuntu.command("mokutil", "echo 'SecureBoot enabled'")

    assert "Enroll MOK" in ubuntu.check()["steps"]["driver"]["warning"]


def test_computer_without_gpu_still_collects(ubuntu: Computer) -> None:
    """GPU가 없으면 드라이버와 Toolkit을 건너뛰고 CPU 묶음을 고르며, 나머지가 되면 준비된 것이다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    _install_all(ubuntu)
    (ubuntu.bin / "nvidia-smi").unlink()
    ubuntu.file("sys/bus/pci/devices/0000:01:00.0/vendor", "0x8086\n")

    found = ubuntu.check()

    assert found["ready"] and found["status"]["toolkit"] == "skipped"
    assert found["checks"]["engine"]["detail"] == "--extra cnn-cpu --extra trees"


def test_new_docker_group_waits_for_login(ubuntu: Computer) -> None:
    """그룹에 넣었지만 다시 로그인하지 않았으면 3으로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#9-환경-확인
    """
    _install_all(ubuntu)
    ubuntu.command(
        "docker",
        'case "$1" in --version) echo "Docker version 29.1.0" ;; compose) echo 5 ;; '
        "*) exit 1 ;; esac",
    )
    ubuntu.command("id", 'if [ "$1" = -un ]; then echo me; else echo me docker; fi')

    found = ubuntu.check()

    assert (found["code"], found["restart"]) == (3, "login")
    assert found["status"]["docker_access"] == "waiting"


def test_env_names_are_checked_without_printing_values(ubuntu: Computer) -> None:
    """빈 이름만 적고, 값은 어떤 출력과 명령에도 나오지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    values = {"ROBOFRAMEWORK_DATA_DIR": f"'{ubuntu.data_dir}'", **SECRETS}
    ubuntu.write_env({**values, "KIS_APP_SECRET": "  # 나중에", "export KIS_APP_KEY": '"x y"'})
    found = ubuntu.check()
    assert found["checks"]["env_file"]["detail"] == "비었거나 없음: KIS_APP_SECRET"
    assert found["status"]["data_dir"] == "warning"
    assert "ROBOFRAMEWORK_COLLECTION_USER=" in found["checks"]["data_dir"]["action"]

    ubuntu.write_env({**values, "ROBOFRAMEWORK_DATA_DIR": "/no/such/folder"})
    ubuntu.env_file.chmod(0o644)
    found = ubuntu.check()
    assert (found["status"]["env_file"], found["status"]["data_dir"]) == ("warning", "action")

    printed = ubuntu.run().stdout + json.dumps(found) + ubuntu.calls.read_text()
    assert not any(secret in printed for secret in SECRETS.values())


def test_blocked_file_server_suggests_another_network(ubuntu: Computer) -> None:
    """서버에는 머리 정보만 묻고, 테마 파일 서버가 막히면 다른 네트워크를 권한다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    ubuntu.command("curl", 'case "$*" in *dws.co.kr*) printf 000; exit 28 ;; *) printf 404 ;; esac')

    found = ubuntu.check()

    names = ("server_kis", "server_portal", "server_master")
    assert [found["status"][name] for name in names] == ["ok", "ok", "warning"]
    assert "핫스팟" in found["checks"]["server_master"]["action"]
    asked = [line for line in ubuntu.calls.read_text().splitlines() if line.startswith("curl")]
    assert len(asked) == 3 and all(" -I " in line for line in asked)

    ubuntu.calls.unlink()
    assert ubuntu.check("--offline")["status"]["server_kis"] == "skipped"
    assert "curl" not in ubuntu.calls.read_text()


def test_single_file_runs_without_the_repository(ubuntu: Computer, tmp_path: Path) -> None:
    """저장소를 받기 전에 이 파일만 옮겨 돌려도 컴퓨터의 상태를 안다.

    @doc: knowledge/semantic/design/Deploy.md#9-환경-확인
    """
    script = tmp_path / "copied" / "setup.sh"
    script.parent.mkdir()
    shutil.copy(SCRIPT, script)

    result = ubuntu.run("--json", script=script)

    found = {item["id"]: item["status"] for item in json.loads(result.stdout)["checks"]}
    assert (found["engine"], found["env_file"]) == ("skipped", "skipped")
    assert found["docker"] == "missing"


def test_mac(tmp_path: Path) -> None:
    """Mac에서는 GPU 도구를 건너뛰고, Docker는 원할 때만 설치할 것으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    mac = Computer(tmp_path)
    mac.command("uname", 'if [ "$1" = -m ]; then echo arm64; else echo Darwin; fi')
    mac.command("sw_vers", "echo 26.6")
    mac.command("brew", "exit 0")
    mac.command("uv", 'if [ "$1" = sync ]; then exit 1; else echo uv; fi')
    _install_rust(mac)

    found = mac.check()
    assert found["platform"] == "mac" and found["order"] == ["libomp", "engine"]
    assert found["steps"]["engine"]["commands"] == ["uv sync --locked --extra cnn --extra trees"]
    assert mac.check("--with-docker")["order"] == ["docker", "libomp", "engine"]


def test_unknown_argument_and_system_are_refused(ubuntu: Computer) -> None:
    """모르는 인자는 2로 끝나고, 지원하지 않는 운영체제에는 설치 명령을 주지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#9-환경-확인
    """
    assert ubuntu.run("--what").returncode == 2

    ubuntu.file("etc/os-release", "ID=fedora\nVERSION_ID=43\n")
    found = ubuntu.check()
    assert found["status"]["os"] == "action" and found["steps"] == {}


# ---- 9.6 키 저장소 ----


def _store(computer: Computer, values: dict[str, str], folder: Path | None = None) -> SecretStore:
    """가짜 홈 폴더(또는 folder)에 진짜 형식의 키 저장소를 만든다."""
    base = folder or computer.home
    store = SecretStore(
        SecretPaths(
            key_file=base / ".config/roboframework/secrets.key",
            store_file=base / ".local/share/roboframework/secrets.json",
        )
    )
    for name, value in values.items():
        store.set(name, value)
    return store


def _collection_store(store: SecretStore) -> Path:
    """저장소 옆에 수집용 저장 파일을 만든다(split-secrets로 나눈 뒤의 모습)."""
    path = store.paths.store_file.with_name("secrets-collection.json")
    split = SecretStore(SecretPaths(key_file=store.paths.key_file, store_file=path))
    split.set("KIS_APP_KEY", "split-value")
    return path


def test_without_store_keys_come_from_env_and_moving_is_explained(ubuntu: Computer) -> None:
    """저장소가 없으면 ok이고, import-env로 옮긴 뒤 줄을 지우는 차례를 알린다.

    @doc: knowledge/semantic/design/Deploy.md#96-키-저장소로-옮기기
    """
    found = ubuntu.check()

    secrets = found["checks"]["secrets"]
    assert secrets["status"] == "ok"
    assert "python -m roboframework.secrets import-env" in secrets["action"]
    assert str(ubuntu.env_file) in secrets["action"]


def test_stored_keys_count_as_filled_and_leftover_lines_are_named(ubuntu: Computer) -> None:
    """저장소의 키는 .env에 없어도 채워진 것이고, .env에도 남은 키는 지울 이름으로 알린다.

    @doc: knowledge/semantic/design/Deploy.md#96-키-저장소로-옮기기
    """
    _collection_store(_store(ubuntu, SECRETS))
    ubuntu.write_env({**_owner(ubuntu), "ROBOFRAMEWORK_DATA_DIR": str(ubuntu.data_dir)})

    found = ubuntu.check()

    assert found["status"]["env_file"] == "ok"
    secrets = found["checks"]["secrets"]
    assert secrets["status"] == "ok"
    assert secrets["detail"] == "저장소에 있음: DART_API_KEY DATA_GO_KR_API_KEY KIS_APP_KEY KIS_APP_SECRET"
    assert "compose.collection.secrets.yaml" in secrets["action"]

    values = {**_owner(ubuntu), "ROBOFRAMEWORK_DATA_DIR": str(ubuntu.data_dir), **SECRETS}
    ubuntu.write_env({**values, "DATA_GO_KR_API_KEY": ""})
    before = ubuntu.env_file.read_text()
    found = ubuntu.check()

    secrets = found["checks"]["secrets"]
    assert secrets["status"] == "warning"
    assert secrets["detail"].endswith("함께 있음: DART_API_KEY KIS_APP_KEY KIS_APP_SECRET")
    assert "지우지 않는다" in secrets["action"]
    assert ubuntu.env_file.read_text() == before
    printed = ubuntu.run().stdout + json.dumps(found)
    assert not any(secret in printed for secret in SECRETS.values())


def test_missing_dart_key_is_only_a_warning(ubuntu: Computer) -> None:
    """선택 키 DART_API_KEY가 .env에도 저장소에도 없으면 env_file이 경고하고 할 일로 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    keys = {name: value for name, value in SECRETS.items() if name != "DART_API_KEY"}
    ubuntu.write_env({**_owner(ubuntu), "ROBOFRAMEWORK_DATA_DIR": str(ubuntu.data_dir), **keys})

    found = ubuntu.check()

    env_file = found["checks"]["env_file"]
    assert env_file["status"] == "warning"
    assert env_file["detail"] == "필요한 이름이 모두 채워짐. 선택 키 없음: DART_API_KEY"
    assert "공시만 꺼진다" in env_file["action"]

    _collection_store(_store(ubuntu, {"DART_API_KEY": "dart-key-value"}))
    assert ubuntu.check()["status"]["env_file"] == "ok"


def test_missing_or_open_key_file_is_an_action(ubuntu: Computer) -> None:
    """저장 파일은 있는데 열쇠 파일이 없거나 다른 사용자가 읽을 수 있으면 할 일이다.

    @doc: knowledge/semantic/design/Deploy.md#96-키-저장소로-옮기기
    """
    store = _store(ubuntu, {"KIS_APP_KEY": "app-key-value"})
    store.paths.key_file.chmod(0o640)
    found = ubuntu.check()
    assert found["status"]["secrets"] == "action"
    assert "chmod 600" in found["checks"]["secrets"]["action"]

    store.paths.key_file.unlink()
    found = ubuntu.check()
    assert found["status"]["secrets"] == "action"
    assert "열쇠 파일" in found["checks"]["secrets"]["detail"]
    assert found["ready"] is False


def test_key_owner_must_match_the_collection_user(ubuntu: Computer) -> None:
    """Ubuntu에서 열쇠 파일 주인의 UID가 수집 컨테이너의 사용자와 다르면 경고한다.

    @doc: knowledge/semantic/design/Deploy.md#96-키-저장소로-옮기기
    """
    store = _store(ubuntu, SECRETS)
    owner = store.paths.key_file.stat()
    ubuntu.write_env(
        {"ROBOFRAMEWORK_DATA_DIR": str(ubuntu.data_dir), "ROBOFRAMEWORK_COLLECTION_USER": "4242:4242"}
    )

    found = ubuntu.check()

    assert found["status"]["secrets"] == "warning"
    wanted = f"ROBOFRAMEWORK_COLLECTION_USER={owner.st_uid}:{owner.st_gid}"
    assert wanted in found["checks"]["secrets"]["action"]


def test_store_paths_follow_the_env_file(ubuntu: Computer, tmp_path: Path) -> None:
    """경로 변수가 환경 변수 파일에 있으면(~ 포함) 그 경로의 저장소를 본다.

    @doc: knowledge/semantic/design/Deploy.md#96-키-저장소로-옮기기
    """
    store = _store(ubuntu, SECRETS, folder=ubuntu.home / "keys")
    _collection_store(store)
    ubuntu.write_env(
        {
            **_owner(ubuntu),
            "ROBOFRAMEWORK_DATA_DIR": str(ubuntu.data_dir),
            "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(store.paths.key_file),
            "ROBOFRAMEWORK_SECRETS_FILE": "~/keys/.local/share/roboframework/secrets.json",
            "ROBOFRAMEWORK_COLLECTION_SECRETS_FILE": "~/keys/.local/share/roboframework/secrets-collection.json",
        }
    )

    found = ubuntu.check()

    assert (found["status"]["env_file"], found["status"]["secrets"]) == ("ok", "ok")


def test_store_without_the_collection_store_explains_the_move(ubuntu: Computer) -> None:
    """저장소는 있는데 수집용 저장 파일이 없으면 다시 띄우기 전의 차례(나누기, copied 확인, up, 되돌리기)를 경고로 알린다.

    @doc: knowledge/semantic/design/Deploy.md#96-키-저장소로-옮기기
    """
    store = _store(ubuntu, SECRETS)
    ubuntu.write_env({**_owner(ubuntu), "ROBOFRAMEWORK_DATA_DIR": str(ubuntu.data_dir)})

    found = ubuntu.check()

    secrets = found["checks"]["secrets"]
    assert secrets["status"] == "warning"
    collection = store.paths.store_file.with_name("secrets-collection.json")
    assert str(collection) in secrets["detail"]
    action = secrets["action"]
    assert f"split-secrets --to {collection} KIS_APP_KEY KIS_APP_SECRET DATA_GO_KR_API_KEY DART_API_KEY" in action
    assert "copied" in action and "compose.collection.secrets.yaml up" in action
    assert "공시를 받으려면 DART_API_KEY" in action
    assert f"ROBOFRAMEWORK_COLLECTION_SECRETS_FILE={store.paths.store_file}" in action
    assert "\n" not in action
    printed = ubuntu.run().stdout + json.dumps(found)
    assert not any(secret in printed for secret in SECRETS.values())

    _collection_store(store)
    assert ubuntu.check()["checks"]["secrets"]["status"] == "ok"


# ---- 9.4 데이터 폴더 채우기 ----

EXAMPLE = "# 데이터 폴더는 절대 경로다\nROBOFRAMEWORK_DATA_DIR=\nKIS_APP_KEY=\n"


def _owner(computer: Computer) -> dict[str, str]:
    """Ubuntu에서 data_dir이 ok로 나오게 하는 수집 컨테이너의 사용자."""
    owner = computer.data_dir.stat()
    return {"ROBOFRAMEWORK_COLLECTION_USER": f"{owner.st_uid}:{owner.st_gid}"}


def test_empty_data_dir_is_filled_with_the_repository_folder(ubuntu: Computer) -> None:
    """비었으면 저장소의 private/data를 제안하고, 동의하면 폴더를 만들어 채운 뒤 ok가 된다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    ubuntu.write_env({**_owner(ubuntu), "ROBOFRAMEWORK_DATA_DIR": "", **SECRETS})
    target = ubuntu.repo / "private" / "data"

    screen = ubuntu.run_on_terminal("y")

    assert "[y/N]" in screen and "바꾸었다." in screen
    assert "전에 받은 시세가 있으면 이 폴더로 옮긴다" in screen
    assert target.is_dir() and not any(target.iterdir())
    assert f"ROBOFRAMEWORK_DATA_DIR={target}\n" in ubuntu.env_file.read_text()
    assert "[됨]     데이터 폴더: " + str(target) in screen
    found = ubuntu.check()
    assert found["status"]["data_dir"] == "ok"
    assert ubuntu.run_on_terminal("y").count("[y/N]") == 0


def test_moved_clone_replaces_the_old_path(ubuntu: Computer) -> None:
    """옛 경로의 폴더가 없고 저장소의 private/data가 있으면 그것으로 바꾸고 폴더를 만들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    target = ubuntu.repo / "private" / "data"
    target.mkdir(parents=True)
    (target / "kept").touch()
    old = "/Users/old/RoboFramework/private/data"
    ubuntu.write_env({**_owner(ubuntu), "ROBOFRAMEWORK_DATA_DIR": old, **SECRETS})

    found = ubuntu.check()
    assert f"ROBOFRAMEWORK_DATA_DIR={target} 로 적는다" in found["checks"]["data_dir"]["action"]

    screen = ubuntu.run_on_terminal("yes")

    assert f"{old} 폴더가 없음" in screen
    assert "새로 만든 빈 폴더" not in screen and (target / "kept").exists()
    assert ubuntu.check()["status"]["data_dir"] == "ok"


def test_missing_old_path_without_repository_folder_is_not_offered(ubuntu: Computer) -> None:
    """있는 폴더를 가리키거나, 옛 경로인데 저장소의 private/data도 없으면 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    assert "[y/N]" not in ubuntu.run_on_terminal("y")

    ubuntu.write_env({"ROBOFRAMEWORK_DATA_DIR": "/no/such/folder", **SECRETS})
    before = ubuntu.env_file.read_bytes()
    screen = ubuntu.run_on_terminal("y")
    assert "[y/N]" not in screen and ubuntu.env_file.read_bytes() == before
    assert not (ubuntu.repo / "private").exists()


def test_missing_env_file_is_copied_from_the_example(tmp_path: Path) -> None:
    """.env가 없으면 .env.example을 복사해 채우고 권한을 600으로 둔다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    mac = _mac(tmp_path)
    mac.env_file.unlink()
    (mac.repo / ".env.example").write_text(EXAMPLE)
    target = mac.repo / "private" / "data"

    screen = mac.run_on_terminal("y")

    assert ".env.example 을 복사해" in screen and "바꾸었다." in screen
    assert mac.env_file.read_text() == EXAMPLE.replace(
        "ROBOFRAMEWORK_DATA_DIR=\n", f"ROBOFRAMEWORK_DATA_DIR={target}\n"
    )
    assert mac.env_file.stat().st_mode & 0o777 == 0o600
    found = mac.check()
    assert found["status"]["data_dir"] == "ok"
    assert found["status"]["env_file"] == "action"


def test_declining_changes_nothing(ubuntu: Computer) -> None:
    """동의하지 않거나 그냥 Enter를 누르면 파일과 폴더를 바꾸지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    ubuntu.write_env({"ROBOFRAMEWORK_DATA_DIR": "", **SECRETS})
    before = ubuntu.env_file.read_bytes()

    for answer in ("n", "", "네"):
        screen = ubuntu.run_on_terminal(answer)
        assert "[y/N]" in screen and "바꾸지 않았다." in screen

    assert ubuntu.env_file.read_bytes() == before
    assert not (ubuntu.repo / "private").exists()


def test_without_terminal_or_with_json_nothing_is_asked(ubuntu: Computer) -> None:
    """터미널이 아니거나 --json이면 묻지 않고 바꾸지 않으며, 적을 값을 할 일에 보인다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    ubuntu.write_env({"ROBOFRAMEWORK_DATA_DIR": "", **SECRETS})
    before = ubuntu.env_file.read_bytes()
    line = f"ROBOFRAMEWORK_DATA_DIR={ubuntu.repo / 'private' / 'data'}"

    text = ubuntu.run()
    found = ubuntu.check()
    json_screen = ubuntu.run_on_terminal("y", "--json")

    assert "[y/N]" not in text.stdout and line in text.stdout
    assert found["status"]["data_dir"] == "action"
    assert line in found["checks"]["data_dir"]["action"]
    assert "폴더가 없으니 만든다" in found["checks"]["data_dir"]["action"]
    assert "[y/N]" not in json_screen and '"version": 1' in json_screen
    assert ubuntu.env_file.read_bytes() == before
    assert not (ubuntu.repo / "private").exists()


def test_other_lines_are_kept_and_values_are_not_shown(ubuntu: Computer) -> None:
    """그 한 줄만 바꾸고 주석, 키, 빈 줄, CRLF는 그대로 두며, 키 값은 화면에 나오지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    target = ubuntu.repo / "private" / "data"
    lines = [
        "# 주석",
        "KIS_APP_KEY=app-key-value",
        "",
        "export ROBOFRAMEWORK_DATA_DIR=/old/first",
        "KIS_APP_SECRET='app-secret-value'\r",
        "  ROBOFRAMEWORK_DATA_DIR=  # 나중에",
        "DATA_GO_KR_API_KEY=portal-key-value",
    ]
    ubuntu.env_file.write_bytes("\n".join(lines).encode())
    ubuntu.env_file.chmod(0o644)

    screen = ubuntu.run_on_terminal("y")

    expected = [*lines[:5], f"ROBOFRAMEWORK_DATA_DIR={target}", lines[6]]
    assert ubuntu.env_file.read_bytes() == ("\n".join(expected) + "\n").encode()
    assert ubuntu.env_file.stat().st_mode & 0o777 == 0o600
    assert not any(secret in screen for secret in SECRETS.values())
    assert not list(ubuntu.repo.glob(".env.setup.*"))


def test_missing_line_is_added_and_odd_paths_are_quoted(tmp_path: Path) -> None:
    """줄이 없으면 끝에 더하고, 빈칸이 든 저장소 경로는 작은따옴표로 감싸 읽은 값이 같다.

    @doc: knowledge/semantic/design/Deploy.md#94-데이터-폴더-채우기
    """
    mac = _mac(tmp_path / "내 폴더")
    mac.write_env(SECRETS)
    target = mac.repo / "private" / "data"

    mac.run_on_terminal("y")

    assert mac.env_file.read_text().endswith(f"ROBOFRAMEWORK_DATA_DIR='{target}'\n")
    found = mac.check()
    assert found["status"]["data_dir"] == "ok"
    assert found["checks"]["data_dir"]["detail"] == str(target)


def _mac(folder: Path) -> Computer:
    """다 갖춘 Mac. 데이터 폴더에 Ubuntu의 주인 확인이 없다."""
    folder.mkdir(parents=True, exist_ok=True)
    mac = Computer(folder)
    mac.command("uname", 'if [ "$1" = -m ]; then echo arm64; else echo Darwin; fi')
    mac.command("sw_vers", "echo 26.6")
    mac.command("brew", "exit 0")
    mac.command("uv", "echo uv")
    return mac


def _without_uv(computer: Computer) -> None:
    """uv와 라이브러리만 빠진 컴퓨터. 설치 스크립트(sh)를 돌리면 uv가 생긴다."""
    _install_all(computer)
    (computer.bin / "uv").unlink()
    later = computer.bin.parent / "uv.later"
    later.write_text(f'#!/bin/bash\necho "uv $*" >> "{computer.calls}"\n')
    later.chmod(0o755)
    computer.command("sh", f'cp "{later}" "{computer.bin}/uv"')


def _called(computer: Computer) -> list[str]:
    return computer.calls.read_text().splitlines() if computer.calls.exists() else []


def test_install_runs_the_steps_in_order_after_consent(ubuntu: Computer) -> None:
    """동의하면 보여 준 명령을 차례로 하고, 한 일을 적은 뒤 다시 확인한다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    _without_uv(ubuntu)

    screen = ubuntu.run_on_terminal("y", "install")

    assert ubuntu.code == 0, screen
    assert "# uv 설치" in screen and "$ curl -LsSf https://astral.sh/uv/install.sh | sh" in screen
    assert "이대로 할까? [y/N]" in screen
    assert screen.index("설치를 마쳤다") < screen.index("모두 준비되었다")
    called = _called(ubuntu)
    installed = called.index("uv sync --locked --extra cnn --extra trees")
    assert called.index("sh ") < installed
    steps = [line.split()[1:3] for line in ubuntu.state_file.read_text().splitlines()]
    assert steps == [["uv", "done"], ["engine", "done"]]


def test_install_without_consent_runs_nothing(ubuntu: Computer) -> None:
    """동의하지 않으면 아무 명령도 하지 않고 적지도 않는다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    _without_uv(ubuntu)

    screen = ubuntu.run_on_terminal("", "install")

    assert ubuntu.code == 1
    assert "설치하지 않았다." in screen
    assert not any(line.split()[0] in {"sh", "sudo"} for line in _called(ubuntu))
    assert not ubuntu.state_file.exists()


def test_failed_step_stops_the_install_and_is_shown_next_time(ubuntu: Computer) -> None:
    """명령 하나가 실패하면 그 뒤를 하지 않고, 다음 설치가 지난 일을 보여 주며 남은 것부터 한다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    _without_uv(ubuntu)
    ubuntu.command("systemctl", 'case "$1" in is-enabled) exit 1 ;; *) exit 0 ;; esac')

    screen = ubuntu.run_on_terminal("y", "install")

    assert ubuntu.code == 1
    assert "[관리자 권한" in screen
    assert "실패: sudo systemctl enable --now docker.service containerd.service" in screen
    assert "여기서 멈췄다" in screen
    assert not any(line.startswith("sh") for line in _called(ubuntu))
    assert ubuntu.state_file.read_text().split()[1:3] == ["docker_boot", "failed"]

    again = ubuntu.run_on_terminal("", "install")
    assert "지난 설치에서 한 일" in again and "docker_boot 실패" in again


def test_docker_group_step_ends_waiting_for_login(ubuntu: Computer) -> None:
    """docker 그룹에 넣으면 다시 로그인해야 하므로 3으로 끝나고 이어서 하라고 알린다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    _install_all(ubuntu)
    grouped = ubuntu.home.parent / "grouped"
    ubuntu.command(
        "docker",
        'case "$1 $2" in "--version "*) echo "Docker version 29.1.0, build x" ;; '
        '"compose version") echo 5.0.1 ;; "info "*) exit 1 ;; esac',
    )
    ubuntu.command(
        "id",
        f'case "$1" in -u) echo 1000 ;; -un) echo me ;; '
        f'*) if [ -e "{grouped}" ]; then echo me sudo docker; else echo me sudo; fi ;; esac',
    )
    ubuntu.command("sudo", f': > "{grouped}"')

    screen = ubuntu.run_on_terminal("y", "install")

    assert ubuntu.code == 3, screen
    assert "sudo usermod -aG docker me" in _called(ubuntu)
    assert "[기다림] Docker 쓰기" in screen
    assert "다시 로그인하거나 다시 켠 뒤" in screen


def test_driver_installed_in_this_boot_waits_for_a_restart(ubuntu: Computer) -> None:
    """드라이버를 깔고 다시 켜지 않았으면 다시 켜기를 기다리고, 다시 켠 뒤에는 그 말을 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    _install_all(ubuntu)
    (ubuntu.bin / "nvidia-smi").unlink()
    ubuntu.file("proc/sys/kernel/random/boot_id", "boot-1\n")
    ubuntu.command("sudo", "exit 0")

    screen = ubuntu.run_on_terminal("y", "install")

    assert ubuntu.code == 3, screen
    assert "sudo ubuntu-drivers install" in _called(ubuntu)
    found = ubuntu.check()
    assert (found["status"]["driver"], found["restart"], found["code"]) == (
        "waiting", "reboot", 3
    )

    ubuntu.file("proc/sys/kernel/random/boot_id", "boot-2\n")
    found = ubuntu.check()
    assert found["status"]["driver"] != "waiting" and found["restart"] == "none"


def test_install_needs_a_person_at_a_terminal(ubuntu: Computer) -> None:
    """터미널이 아니거나 --json이면 설치하지 않고 2로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    _without_uv(ubuntu)

    for args in (("install",), ("install", "--json")):
        result = ubuntu.run(*args)
        assert result.returncode == 2
        assert "터미널" in result.stderr
    assert not any(line.split()[0] in {"sh", "sudo"} for line in _called(ubuntu))


def test_install_on_a_ready_computer_asks_nothing(ubuntu: Computer) -> None:
    """설치할 것이 없으면 묻지 않고 확인 결과만 보인다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    _install_all(ubuntu)

    screen = ubuntu.run_on_terminal("", "install")

    assert ubuntu.code == 0
    assert "모두 준비되었다" in screen and "이대로 할까" not in screen


def test_rust_and_linker_come_before_the_engine(ubuntu: Computer) -> None:
    """Rust와 C 링커가 없으면 공식 방법으로 까는 단계를 엔진보다 먼저 두고, 엔진은 그것부터 하라고 한다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    _install_all(ubuntu)
    for name in ("cc", "rustc", "cargo"):
        (ubuntu.bin / name).unlink()

    found = ubuntu.check()

    assert found["order"] == ["linker", "rust", "engine"]
    assert found["steps"]["linker"]["commands"] == [
        "sudo apt-get update",
        "sudo apt-get install -y build-essential",
    ]
    assert found["steps"]["rust"]["commands"] == [
        "curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh"
    ]
    assert not found["steps"]["rust"]["needs_admin"]
    assert "Rust와 C 링커를 먼저" in found["checks"]["engine"]["detail"]
    assert not any(line.startswith("uv sync") for line in _called(ubuntu))


def test_rust_in_the_cargo_folder_is_found(ubuntu: Computer) -> None:
    """PATH에 없어도 rustup이 기본으로 까는 ~/.cargo/bin의 Rust를 찾는다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    _install_all(ubuntu)
    _install_rust(ubuntu, folder=ubuntu.home / ".cargo" / "bin")

    found = ubuntu.check()

    assert found["status"]["rust"] == "ok" and found["ready"]
    assert found["checks"]["rust"]["detail"] == "rustc 1.92"


def test_old_rust_is_updated_only_through_rustup(ubuntu: Computer) -> None:
    """낮은 Rust는 rustup이 있으면 rustup으로 올리고, 배포판으로 깔았으면 할 일만 적는다.

    @doc: knowledge/semantic/design/Deploy.md#91-확인하는-것
    """
    _install_all(ubuntu)
    _install_rust(ubuntu, version="1.75.0")

    found = ubuntu.check()
    assert found["status"]["rust"] == "action" and "rust" not in found["steps"]
    assert "sudo apt-get remove rustc cargo" in found["checks"]["rust"]["action"]

    ubuntu.command("rustup", "exit 0")
    found = ubuntu.check()
    assert found["steps"]["rust"]["commands"] == ["rustup update stable", "rustup default stable"]


def test_mac_install_stops_after_the_command_line_tools(tmp_path: Path) -> None:
    """Mac에서 Xcode Command Line Tools 창을 띄우면 그 뒤를 하지 않고 창을 마친 뒤 다시 하라고 한다.

    @doc: knowledge/semantic/design/Deploy.md#95-설치
    """
    mac = Computer(tmp_path)
    mac.command("uname", 'if [ "$1" = -m ]; then echo arm64; else echo Darwin; fi')
    mac.command("sw_vers", "echo 26.6")
    mac.command("brew", 'if [ "$1" = list ]; then echo "libomp 21.1.0"; fi')
    mac.command("uv", 'if [ "$1" = sync ]; then exit 1; else echo uv; fi')
    _install_rust(mac)
    mac.command("xcode-select", 'if [ "$1" = -p ]; then exit 2; fi')
    mac.write_env({"ROBOFRAMEWORK_DATA_DIR": str(mac.data_dir), **SECRETS})

    found = mac.check()
    assert found["order"] == ["linker", "engine"]
    assert found["steps"]["linker"]["commands"] == ["xcode-select --install"]

    screen = mac.run_on_terminal("y", "install")

    assert mac.code == 1, screen
    assert "xcode-select --install" in _called(mac)
    assert "창에서 설치를 마친 뒤" in screen
    assert not any(line.startswith("uv sync --locked") for line in _called(mac))
