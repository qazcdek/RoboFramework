"""격리 실행을 진짜 docker로 본다(7절 2~4단계). `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다.

이미 있는 이미지를 진입점만 바꿔 쓰고, 컨테이너 이름에 `iso-test`를 붙이며 자기 것만 지운다.

@doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
"""

import json
import os
import time
import shutil
import subprocess
from pathlib import Path

import pytest

from roboframework.isolation import (
    SandboxCrashed,
    SandboxLimits,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxSpec,
    SandboxTimeout,
    run_once,
)

IMAGE = os.environ.get("ROBOFRAMEWORK_SANDBOX_TEST_IMAGE", "roboframework-collection:local")
PREFIX = "iso-test"

PROBE = r'''
import json, os, socket, subprocess, sys, time
request = json.loads(sys.stdin.readline())
action = request["action"]
result = {}
if action == "probe":
    try:
        socket.create_connection(("1.1.1.1", 53), timeout=2)
        result["network"] = "open"
    except OSError:
        result["network"] = "blocked"
    try:
        open("/etc/escape", "w")
        result["rootfs"] = "writable"
    except OSError:
        result["rootfs"] = "read-only"
    try:
        open("/code/escape", "w")
        result["code"] = "writable"
    except OSError:
        result["code"] = "read-only"
    result["docker_sock"] = os.path.exists("/var/run/docker.sock") or os.path.exists("/run/docker.sock")
    result["processes"] = sorted(p for p in os.listdir("/proc") if p.isdigit())
    result["uid"] = os.getuid()
    result["input"] = open("/in/data.txt").read()
    result["home_visible"] = os.path.exists("/home") and len(os.listdir("/home")) > 0
elif action == "oom":
    blocks = []
    while True:
        blocks.append(bytearray(64 * 1024 * 1024))
elif action == "fork":
    children = 0
    try:
        for _ in range(500):
            subprocess.Popen(["sleep", "30"])
            children += 1
    except OSError:
        pass
    result["children"] = children
elif action == "tmpfs":
    try:
        with open("/tmp/fill", "wb") as f:
            for _ in range(64):
                f.write(b"0" * (1024 * 1024))
                f.flush()
        result["tmpfs"] = "unbounded"
    except OSError as e:
        result["tmpfs"] = e.errno
elif action == "sleep":
    time.sleep(600)
elif action == "tricks":
    os.mkfifo("/out/weights.npy")
    os.symlink("/etc/passwd", "/out/model.safetensors")
    os.makedirs("/out/deep/locked")
    open("/out/deep/locked/f", "w").write("x")
    os.chmod("/out/deep/locked", 0)
    os.chmod("/out/deep", 0)
elif action == "big":
    with open("/out/big.npy", "wb") as f:
        for _ in range(8):
            f.write(b"0" * (1024 * 1024))
            f.flush()
elif action == "fallocate":
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    errors, reserved = [], 0
    for index in range(20):  # 파일마다 fsize 한도 아래로 15MB씩, 크기는 0인 채로
        fd = os.open(f"/out/hole{index}.npy", os.O_WRONLY | os.O_CREAT, 0o644)
        code = libc.fallocate(fd, 1, ctypes.c_long(0), ctypes.c_long(15 * 1024 * 1024))  # FALLOC_FL_KEEP_SIZE
        errors.append(ctypes.get_errno() if code != 0 else 0)
        reserved += os.fstat(fd).st_blocks * 512
        os.close(fd)
    for index in range(20):
        os.unlink(f"/out/hole{index}.npy")
    result["errors"] = errors
    result["reserved"] = reserved
elif action == "empty_dirs":
    count = 0
    try:
        while True:
            os.mkdir(f"/out/d{count}")
            count += 1
    except OSError:
        pass
    sys.exit(0)
elif action == "deep":
    long = "x" * 255
    path = "/out"
    try:
        while True:
            path = path + "/" + long
            os.mkdir(path)
    except OSError:
        pass
    open("/out/" + "y" * 250 + ".npy", "wb").write(b"1")
elif action == "hide_and_wait":
    os.mkdir("/out/hidden")
    os.chmod("/out/hidden", 0)
    time.sleep(request.get("seconds", 3))
elif action == "many_files":
    count = 0
    try:
        while True:
            open(f"/out/f{count}.npy", "wb").close()
            count += 1
    except OSError:
        pass
    sys.exit(0)
elif action == "fill":
    try:
        with open("/out/fill.npy", "wb") as f:
            while True:
                f.write(b"0" * (1024 * 1024))
                f.flush()
    except OSError:
        pass
    sys.exit(0)
elif action == "noise":
    sys.stderr.write("\x1b[31mred\x1b]0;title\x07\u202eevil\n")
    sys.exit(4)
elif action == "crash":
    print("boom", file=sys.stderr)
    sys.exit(3)
with open("/out/result.json", "w") as f:
    json.dump(result, f)
'''


def _docker_ready() -> bool:
    if shutil.which("docker") is None or shutil.which("systemd-run") is None:
        return False
    found = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, check=False)
    return found.returncode == 0


pytestmark = pytest.mark.skipif(not _docker_ready(), reason=f"docker, systemd-run, or {IMAGE} missing")


def _own_containers() -> list[str]:
    listed = subprocess.run(
        ["docker", "ps", "--all", "--quiet", "--filter", f"name=^{PREFIX}-"],
        capture_output=True, text=True, check=False,
    )
    return listed.stdout.split()


def _own_volumes() -> list[str]:
    listed = subprocess.run(
        ["docker", "volume", "ls", "--quiet", "--filter", f"name=^{PREFIX}-"],
        capture_output=True, text=True, check=False,
    )
    return listed.stdout.split()


def _own_timers() -> list[str]:
    listed = subprocess.run(
        ["systemctl", "--user", "list-units", "--all", "--plain", "--no-legend", f"sandbox-kill-{PREFIX}-*"],
        capture_output=True, text=True, check=False,
    )
    return [line.split()[0] for line in listed.stdout.splitlines() if line.strip()]


@pytest.fixture
def sandbox(tmp_path):
    """시험용 실행 요청을 만들고, 끝나면 `iso-test` 컨테이너와 타이머가 남지 않았는지 보고 남은 자기 것만 지운다.

    @doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
    """
    code = tmp_path / "agent"
    code.mkdir()
    (code / "main.py").write_text(PROBE)
    data = tmp_path / "data.txt"
    data.write_text("hello")
    work = tmp_path / "home" / ".local" / "state" / "roboframework" / "sandbox"
    env = {"HOME": str(tmp_path / "home")}

    def run(action: str, request: dict | None = None, **limits):
        values = {"wall_seconds": 60, "answer_seconds": 30, "memory_mb": 512, "tmp_mb": 16, "output_mb": 64, "file_mb": 32} | limits
        spec = SandboxSpec(
            image=IMAGE,
            command=("python", "main.py"),
            code_source=code,
            inputs={"data.txt": data},
            work_root=work,
            limits=SandboxLimits(**values),
            name_prefix=PREFIX,
        )
        return run_once(spec, {"action": action, **(request or {})}, environ=env)

    yield run
    left = _own_containers()
    timers = _own_timers()
    for container in left:  # 자기 것만 지운다
        subprocess.run(["docker", "rm", "--force", container], capture_output=True, check=False)
    for unit in timers:
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, check=False)
    volumes = _own_volumes()
    for volume in volumes:
        subprocess.run(["docker", "volume", "rm", "--force", volume], capture_output=True, check=False)
    assert left == [] and timers == [] and volumes == [], f"left behind: {left} {timers} {volumes}"
    assert sorted(p.name for p in work.iterdir()) == [".roboframework-sandbox"]


def test_lockdown_is_enforced(sandbox) -> None:
    """네트워크 없음, 읽기 전용 루트와 코드, Docker 소켓 없음, 65534, 자기 프로세스만 보임, 입력 읽기.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    result = sandbox("probe")
    seen = json.loads(result.outputs["result.json"])
    assert seen["network"] == "blocked" and seen["rootfs"] == "read-only" and seen["code"] == "read-only"
    assert seen["docker_sock"] is False and seen["uid"] == 65534 and seen["input"] == "hello"
    assert len(seen["processes"]) <= 2  # init과 python
    assert seen["home_visible"] is False


def test_memory_limit_is_oom(sandbox) -> None:
    """메모리 한도를 넘으면 `SandboxMemoryExceeded`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    with pytest.raises(SandboxMemoryExceeded):
        sandbox("oom", memory_mb=128)


def test_process_and_tmpfs_limits(sandbox) -> None:
    """프로세스 수 한도에서 더 만들지 못하고, tmpfs 한도에서 쓰기가 막힌다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    forked = json.loads(sandbox("fork", pids=32).outputs["result.json"])
    assert forked["children"] < 32
    filled = json.loads(sandbox("tmpfs", tmp_mb=8).outputs["result.json"])
    assert filled["tmpfs"] == 28  # ENOSPC


def test_timeout_leaves_nothing(sandbox) -> None:
    """벽시계 한도를 넘으면 ID로 죽이고 `SandboxTimeout`, 컨테이너와 타이머가 남지 않는다(고정물이 본다).

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    with pytest.raises(SandboxTimeout):
        sandbox("sleep", wall_seconds=3, answer_seconds=1)


def test_output_tricks_are_skipped_and_cleaned(sandbox) -> None:
    """FIFO와 링크는 꺼내지 않고, 0000 폴더도 볼륨과 함께 사라진다(고정물이 본다).

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    result = sandbox("tricks")
    assert set(result.outputs) == {"result.json"}
    assert set(result.skipped) == {"weights.npy", "model.safetensors", "deep"}


def test_crash_reports_exit_code(sandbox) -> None:
    """0이 아닌 종료는 종료 코드와 표준 오류의 끝을 담은 `SandboxCrashed`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    with pytest.raises(SandboxCrashed) as caught:
        sandbox("crash")
    assert caught.value.exit_code == 3


def test_output_folder_limit(sandbox) -> None:
    """파일 크기 한도(`fsize`)에서 큰 출력을 쓰지 못한다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    with pytest.raises((SandboxCrashed, SandboxOutputTooLarge)):
        sandbox("big", output_mb=4, file_mb=2)


def test_fallocate_cannot_reserve_beyond_the_volume(sandbox) -> None:
    """`fallocate(FALLOC_FL_KEEP_SIZE)`로 크기 0인 채 한도를 넘게 잡으려 해도 tmpfs가 ENOSPC로 막는다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    seen = json.loads(sandbox("fallocate", output_mb=20, file_mb=20, max_files=64).outputs["result.json"])
    assert 28 in seen["errors"] and seen["reserved"] <= 20 * 1024 * 1024


@pytest.mark.parametrize("action", ["empty_dirs", "many_files", "fill"])
def test_filling_the_volume_is_output_too_large(sandbox, action) -> None:
    """빈 폴더, 많은 파일, 큰 파일로 볼륨을 채우면 커널이 멈추고 `SandboxOutputTooLarge`. 호스트 디스크는 쓰지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    with pytest.raises(SandboxOutputTooLarge):
        sandbox(action, output_mb=8, file_mb=8, max_files=64)


def test_deep_long_paths_do_not_break_reading(sandbox) -> None:
    """긴 이름의 깊은 폴더와 긴 이름의 파일이 있어도 꺼내기가 깨지지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    with pytest.raises(SandboxOutputTooLarge):  # 폴더를 inode 한도까지 만들었다
        sandbox("deep", max_files=16)
    result = sandbox("deep", max_files=512)
    assert "y" * 250 + ".npy" in result.outputs and "x" * 255 in result.skipped


def test_hidden_folder_and_host_writes_do_not_kill(sandbox, tmp_path) -> None:
    """읽지 못하는 폴더를 숨기고 그동안 호스트가 디스크에 40MB를 써도 잘못 죽이지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    import threading

    def write() -> None:
        time.sleep(0.5)
        (tmp_path / "host-write.bin").write_bytes(b"0" * (40 * 1024 * 1024))

    writer = threading.Thread(target=write)
    writer.start()
    result = sandbox("hide_and_wait", {"seconds": 3}, output_mb=20, file_mb=20)
    writer.join()
    assert result.skipped == ("hidden",)


def test_stderr_tail_has_no_control_characters(sandbox) -> None:
    """표준 오류의 끝은 제어 문자와 방향 바꾸기 문자를 지운 뒤 내놓는다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """
    with pytest.raises(SandboxCrashed) as caught:
        sandbox("noise")
    tail = caught.value.stderr_tail
    assert "\x1b" not in tail and "\x07" not in tail and "\u202e" not in tail and "red" in tail
