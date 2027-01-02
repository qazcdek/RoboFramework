"""격리 실행을 진짜 docker로 본다(7절 2~7단계). `ROBOFRAMEWORK_DOCKER_TESTS=1`일 때만 돈다.

만들어 둔 샌드박스 이미지를 쓰고(여기서 만들지 않는다), 컨테이너 이름에 돌릴 때마다 다른 앞말(`iso-test-<무작위>`)을 붙이며 자기 것만 지운다.

@doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
"""

import errno
import json
import os
import shutil
import socket
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from roboframework.isolation import (
    SANDBOX_IMAGE,
    SandboxCrashed,
    SandboxLimits,
    SandboxMemoryExceeded,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxSpec,
    SandboxTimeout,
    SandboxUnavailable,
    image_id,
    open_session,
    run_once,
    session_command,
    session_helper,
)
from roboframework.isolation.session import SESSION_HELPER

IMAGE = os.environ.get("ROBOFRAMEWORK_SANDBOX_TEST_IMAGE", SANDBOX_IMAGE)
# 함께 도는 다른 시험의 것을 남은 것으로 세거나 지우지 않게 돌릴 때마다 다르다.
PREFIX = f"iso-test-{uuid.uuid4().hex[:8]}"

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
    """남은 자기 컨테이너마다 `이름 | 상태 | 만든 때`."""
    listed = subprocess.run(
        ["docker", "ps", "--all", "--filter", f"name=^{PREFIX}-", "--format", "{{.Names}} | {{.Status}} | {{.CreatedAt}}"],
        capture_output=True, text=True, check=True,
    )
    return listed.stdout.splitlines()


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
    """시험용 실행 요청을 만들고, 끝나면 이 앞말의 컨테이너와 타이머가 남지 않았는지 보고 남은 자기 것만 지운다.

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
    _check_nothing_left(work)


def _remove_what_is_left() -> str:
    """남은 자기 컨테이너, 타이머, 볼륨을 지우고, 무엇이 어느 시험에서 남았는지 적은 글을 돌려준다. 없으면 빈 글."""
    left = _own_containers()
    timers = _own_timers()
    for container in left:  # 자기 것만 지운다
        subprocess.run(["docker", "rm", "--force", container.split(" | ")[0]], capture_output=True, check=False)
    for unit in timers:
        subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, check=False)
    volumes = _own_volumes()
    for volume in volumes:
        subprocess.run(["docker", "volume", "rm", "--force", volume], capture_output=True, check=False)
    if not (left or timers or volumes):
        return ""
    return f"left behind at {os.environ.get('PYTEST_CURRENT_TEST')}: containers {left}, timers {timers}, volumes {volumes}"


@pytest.fixture(scope="module", autouse=True)
def nothing_left_at_the_end() -> Iterator[None]:
    """시험이 모두 끝난 뒤 이 앞말의 컨테이너, 타이머, 볼륨이 하나도 없는지 본다.

    @doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
    """
    yield
    assert _remove_what_is_left() == ""


def _check_nothing_left(work: Path) -> None:
    """이 앞말의 컨테이너, 타이머, 볼륨, 실행 폴더가 남지 않았는지 보고, 남은 자기 것만 지운다."""
    assert _remove_what_is_left() == ""
    assert sorted(p.name for p in work.iterdir()) == [".lock", ".roboframework-sandbox"]


AGENT = r'''
import os, sys, time
seen = []
def predict(message):
    action = message.get("action", "echo")
    print("noise from print")
    os.write(1, b"raw write to fd 1\n")
    if action == "sleep":
        time.sleep(120)
    if action == "spoof":
        os.write(3, b'{"v": 1, "id": 1, "x": NaN}\n')
    if action == "crash":
        raise RuntimeError("agent broke")
    seen.append(message["day"])
    return {"days": list(seen), "input": open("/in/data.txt").read(), "uid": os.getuid()}
'''


@pytest.fixture
def agent_session(tmp_path):
    """세션 도우미로 에이전트 코드를 여는 함수. 끝나면 이 앞말의 것이 남지 않았는지 본다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    code = tmp_path / "agent"
    code.mkdir()
    (code / "agent.py").write_text(AGENT)
    data = tmp_path / "data.txt"
    data.write_text("hello")
    work = tmp_path / "home" / ".local" / "state" / "roboframework" / "sandbox"
    env = {"HOME": str(tmp_path / "home")}

    def start(source: str | None = None, **limits):
        if source is not None:
            (code / "agent.py").write_text(source)
        values = {"wall_seconds": 120, "answer_seconds": 30, "memory_mb": 512, "tmp_mb": 16, "output_mb": 64, "file_mb": 32} | limits
        spec = SandboxSpec(
            image=IMAGE,
            command=session_command("agent", "predict"),
            code_source=code,
            inputs={"data.txt": data},
            work_root=work,
            limits=SandboxLimits(**values),
            name_prefix=PREFIX,
        )
        return open_session(spec, environ=env)

    yield start
    _check_nothing_left(work)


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


INSIDE = r'''
import importlib.metadata, importlib.util, json, os, shutil, sys
import numpy
found = {
    "uid": [os.getuid(), os.getgid()],
    "env": sorted(os.environ),
    "packages": sorted(item.name for item in importlib.metadata.distributions()),
    "modules": [name for name in ("roboframework", "roboframework_native", "torch", "pyarrow", "pip") if importlib.util.find_spec(name)],
    "programs": [name for name in ("pip", "uv", "docker", "cargo") if shutil.which(name)],
    "project": sorted(os.path.join(at, name) for top in ("/usr", "/opt", "/etc", "/home", "/root", "/srv", "/var")
                      for at, folders, files in os.walk(top) for name in folders + files if "roboframework" in name.lower()),
    "opt": sorted(os.path.join(at, name) for at, _, files in os.walk("/opt") for name in files),
    "set_id": sorted(os.path.join(at, name) for at, folders, files in os.walk("/") if not at.startswith(("/proc", "/sys", "/dev"))
                     for name in folders + files if os.lstat(os.path.join(at, name)).st_mode & 0o6000),
    "encoding": sys.getfilesystemencoding(),
}
values = numpy.random.default_rng(0).normal(size=(300, 300))
found["solved"] = bool(numpy.allclose(numpy.linalg.solve(values, values @ numpy.ones(300)), 1.0))
open("/out/result.json", "w").write(json.dumps(found))
'''


@pytest.mark.skipif(IMAGE != SANDBOX_IMAGE, reason="another image was given")
def test_the_image_has_only_the_helper_and_numpy(tmp_path) -> None:
    """이미지의 설정에는 PATH와 정리용 라벨뿐이고(키 이름의 `ENV`와 Compose 라벨이 없음), 안에는 numpy와 도우미 한 파일만 있다. 우리 패키지가 없고 65534로 돌며, 도우미는 지금 코드와 바이트까지 같다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    shown = subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True, text=True, check=True)
    config = json.loads(shown.stdout)[0]["Config"]
    assert [item.partition("=")[0] for item in config.get("Env") or []] in ([], ["PATH"])
    assert config["Labels"] == {"org.roboframework.project": "roboframework"}
    assert config["User"] == "65534:65534" and not config.get("Entrypoint") and not config.get("Volumes")
    helper = subprocess.run(
        ["docker", "run", "--rm", "--pull", "never", "--name", f"{PREFIX}-helper", "--network", "none", "--read-only", IMAGE, "cat", SESSION_HELPER],
        capture_output=True, check=True, timeout=60)
    assert helper.stdout == Path(session_helper.__file__).read_bytes(), "build the image again with a new version"
    code = tmp_path / "agent"
    code.mkdir()
    (code / "main.py").write_text(INSIDE)
    work = tmp_path / "home" / "sandbox"
    spec = SandboxSpec(
        image=IMAGE, command=("python", "main.py"), code_source=code, work_root=work, name_prefix=PREFIX,
        limits=SandboxLimits(wall_seconds=60, answer_seconds=30, memory_mb=512, tmp_mb=16, output_mb=64, file_mb=32))
    found = json.loads(run_once(spec, {}, environ={"HOME": str(tmp_path / "home")}).outputs["result.json"])
    _check_nothing_left(work)
    assert found.pop("env") == ["HOME", "HOSTNAME", "LC_CTYPE", "PATH"]
    assert found == {"uid": [65534, 65534], "packages": ["numpy"], "modules": [], "programs": [], "project": [],
                     "opt": [SESSION_HELPER], "set_id": [], "encoding": "utf-8", "solved": True}


def _spec_of(tmp_path: Path, image: str) -> tuple[SandboxSpec, dict[str, str]]:
    code = tmp_path / "agent"
    code.mkdir(exist_ok=True)
    (code / "main.py").write_text("open('/out/result.json', 'w').write('1')")
    spec = SandboxSpec(
        image=image, command=("python", "main.py"), code_source=code, work_root=tmp_path / "home" / "sandbox", name_prefix=PREFIX,
        limits=SandboxLimits(wall_seconds=60, answer_seconds=30, memory_mb=512, tmp_mb=16, output_mb=64, file_mb=32))
    return spec, {"HOME": str(tmp_path / "home")}


def test_a_missing_image_is_not_looked_for_outside(tmp_path) -> None:
    """없는 이미지는 밖에 묻지 않고 `SandboxUnavailable`이다. 이름의 저장소가 이 컴퓨터의 닫힌 포트라, 묻는다면 연결 오류가 나고 이름이 밖으로 나가지도 않는다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    missing = "localhost:1/iso-test:missing"
    spec, env = _spec_of(tmp_path, missing)
    for call in (lambda: run_once(spec, {}, environ=env), lambda: open_session(spec, environ=env), lambda: image_id(missing)):
        with pytest.raises(SandboxUnavailable, match="No such image") as raised:
            call()
        assert "connect" not in str(raised.value) and "pull" not in str(raised.value)
    _check_nothing_left(spec.work_root)


def test_an_image_id_keeps_running_after_the_name_moves(tmp_path) -> None:
    """이름표를 다른 이미지에 옮겨도 앞서 얻은 ID로는 그 이미지가 돈다. 이름표로 부르면 옮긴 이미지라 돌지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#37-샌드박스-이미지
    """
    name = f"iso-test-{uuid.uuid4().hex[:8]}:moved"
    empty = subprocess.run(["docker", "import", "-"], input=b"\0" * 10240, capture_output=True, check=True).stdout.decode().strip()
    try:
        subprocess.run(["docker", "tag", IMAGE, name], check=True)
        pinned = image_id(name)
        assert pinned == image_id(IMAGE) and pinned.startswith("sha256:")
        subprocess.run(["docker", "tag", empty, name], check=True)
        assert image_id(name) == empty
        spec, env = _spec_of(tmp_path, pinned)
        assert run_once(spec, {}, environ=env).outputs["result.json"] == b"1"
        moved, _ = _spec_of(tmp_path, name)
        with pytest.raises(SandboxUnavailable):
            run_once(moved, {}, environ=env)
        _check_nothing_left(spec.work_root)
    finally:
        subprocess.run(["docker", "image", "rm", name], capture_output=True, check=False)
        subprocess.run(["docker", "image", "rm", empty], capture_output=True, check=False)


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


def test_session_answers_day_by_day_despite_prints(agent_session) -> None:
    """세션은 하루치씩 답하고, 에이전트의 `print`와 1번 기술자 쓰기가 답 줄을 깨지 않는다. 65534로 입력을 읽는다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    with agent_session() as session:
        first = session.ask({"day": "2027-01-04"})
        second = session.ask({"day": "2027-01-05"})
    assert first == {"days": ["2027-01-04"], "input": "hello", "uid": 65534}
    assert second["days"] == ["2027-01-04", "2027-01-05"]


def test_session_answer_limit_kills_and_leaves_nothing(agent_session) -> None:
    """답이 `answer_seconds` 안에 오지 않으면 죽이고 `SandboxTimeout`, 컨테이너와 타이머가 남지 않는다(고정물이 본다).

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    with agent_session(answer_seconds=2) as session:
        with pytest.raises(SandboxTimeout):
            session.ask({"day": "2027-01-04", "action": "sleep"})


def test_session_spoofed_answer_and_crash(agent_session) -> None:
    """에이전트가 답 기술자에 NaN 줄을 쓰면 `SandboxProtocolError`, 함수가 예외를 내면 표준 오류의 끝을 담은 `SandboxCrashed`.

    @doc: knowledge/semantic/design/Isolation.md#45-실패의-종류
    """
    with agent_session() as session:
        with pytest.raises(SandboxProtocolError):
            session.ask({"day": "2027-01-04", "action": "spoof"})
    with agent_session() as session:
        with pytest.raises(SandboxCrashed) as caught:
            session.ask({"day": "2027-01-04", "action": "crash"})
    assert "agent broke" in caught.value.stderr_tail


def test_session_exception_inside_with_removes_the_container(agent_session) -> None:
    """`with` 안에서 부르는 쪽의 예외가 나도 컨테이너를 지운다(고정물이 본다).

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    with pytest.raises(KeyError):
        with agent_session() as session:
            session.ask({"day": "2027-01-04"})
            raise KeyError("caller bug")



def _rss_mb() -> float:
    for line in Path("/proc/self/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return 0.0


FLOOD = r"""
import os, threading
def _flood():
    line = b'{"v": 1, "id": 1}\n' * 4096
    while True:
        os.write(3, line)
threading.Thread(target=_flood, daemon=True).start()
def predict(message):
    return {}
"""


def test_session_flood_of_unasked_lines_is_killed_without_growing_memory(agent_session) -> None:
    """안쪽이 묻지 않은 답 줄을 쏟아 내면 쌓지 않고 곧바로 죽인다. 부르는 쪽의 메모리가 늘지 않고 다음 `ask`는 `SandboxProtocolError`.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    before = _rss_mb()
    with agent_session(FLOOD) as session:
        time.sleep(3)
        grown = _rss_mb() - before
        started = time.monotonic()
        with pytest.raises(SandboxProtocolError, match="not asked"):
            session.ask({"day": "2027-01-04"})
        assert time.monotonic() - started < 5
    assert grown < 100, f"caller memory grew {grown:.0f}MB"


ENDLESS = r"""
import os
def predict(message):
    chunk = b"x" * 65536
    while True:
        os.write(3, chunk)
"""


def test_session_endless_line_does_not_block_the_kill(agent_session) -> None:
    """끝나지 않는 한 줄은 2MB에서 `SandboxProtocolError`이고, 그 뒤의 출력도 읽어 버려 `docker kill`과 거두기가 막히지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    before = _rss_mb()
    started = time.monotonic()
    with agent_session(ENDLESS) as session:
        with pytest.raises(SandboxProtocolError, match="exceeds"):
            session.ask({"day": "2027-01-04"})
    assert time.monotonic() - started < 30 and _rss_mb() - before < 100


DEAF = r"""
import time
time.sleep(600)  # 표준 입력을 읽지 않는다
def predict(message):
    return {}
"""


def test_session_request_write_into_a_full_pipe_times_out(agent_session) -> None:
    """안쪽이 표준 입력을 읽지 않아 큰 요청의 쓰기가 막히면 `answer_seconds`에 죽이고 `SandboxTimeout`.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    started = time.monotonic()
    with agent_session(DEAF, answer_seconds=3) as session:
        with pytest.raises(SandboxTimeout):
            session.ask({"day": "2027-01-04", "pad": "x" * (4 * 1024 * 1024)})
    assert time.monotonic() - started < 30


CALLER = r"""
import json, sys
from pathlib import Path
from roboframework.isolation import SandboxLimits, SandboxSpec, open_session, session_command
args = json.loads(sys.argv[1])
spec = SandboxSpec(
    image=args["image"], command=session_command("agent", "predict"), code_source=Path(args["code"]),
    work_root=Path(args["work"]), name_prefix=args["prefix"],
    limits=SandboxLimits(wall_seconds=3600, answer_seconds=3600, memory_mb=512, tmp_mb=16, output_mb=64, file_mb=32),
)
with open_session(spec, environ={"HOME": args["home"]}) as session:
    print("asking", flush=True)
    session.ask({"day": "2027-01-04", "pad": "x" * (4 * 1024 * 1024)})
"""


def test_session_ctrl_c_while_writing_a_big_request_kills_at_once(tmp_path) -> None:
    """표준 입력을 읽지 않는 안쪽에 4MB를 쓰는 중에 부르는 파이썬 프로세스만 Ctrl-C(SIGINT)를 받아도, 한도(1시간)를 기다리지 않고 곧바로 죽이고 거둔다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    import signal
    import sys

    code = tmp_path / "agent"
    code.mkdir()
    (code / "agent.py").write_text(DEAF)
    home = tmp_path / "home"
    work = home / ".local" / "state" / "roboframework" / "sandbox"
    settings = {"image": IMAGE, "code": str(code), "work": str(work), "home": str(home), "prefix": PREFIX}
    caller = subprocess.Popen(
        [sys.executable, "-c", CALLER, json.dumps(settings)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, env={**os.environ, "HOME": str(home)},
    )
    try:
        assert caller.stdout is not None and caller.stdout.readline() == b"asking\n"
        time.sleep(2)  # 쓰기가 파이프에서 막히게 둔다
        started = time.monotonic()
        os.kill(caller.pid, signal.SIGINT)  # 파이썬 프로세스에만 보낸다(docker CLI는 받지 않음)
        caller.wait(timeout=60)
        assert time.monotonic() - started < 30
    finally:
        if caller.poll() is None:
            caller.kill()
            caller.wait()
    _check_nothing_left(work)


ABANDONED = r"""
import json, sys, time
from pathlib import Path
from roboframework.isolation import SandboxLimits, SandboxSpec, open_session, run_once
args = json.loads(sys.argv[1])
limits = SandboxLimits(
    wall_seconds=args["wall"], answer_seconds=min(5, args["wall"]), memory_mb=512, tmp_mb=16, output_mb=64, file_mb=32,
)
spec = SandboxSpec(
    image=args["image"], command=("python", "-c", "import time; time.sleep(3600)"), code_source=Path(args["code"]),
    work_root=Path(args["work"]), name_prefix=args["prefix"], limits=limits,
)
if args["kind"] == "session":
    session = open_session(spec, environ={"HOME": args["home"]})
    print("open", flush=True)
    time.sleep(3600)
else:
    print("open", flush=True)
    run_once(spec, {}, environ={"HOME": args["home"]})
"""
DEAD_PREFIX = f"{PREFIX}-dead"


def _abandon(tmp_path: Path, kind: str, wall: int) -> tuple[Path, dict]:
    """격리 실행을 부른 파이썬 프로세스를 띄웠다가 SIGKILL한다(그 프로세스의 `with`와 `finally`는 돌지 않는다)."""
    import signal
    import sys

    code = tmp_path / "agent"
    code.mkdir(exist_ok=True)
    (code / "agent.py").write_text("pass\n")
    home = tmp_path / "home"
    work = home / ".local" / "state" / "roboframework" / "sandbox"
    settings = {
        "image": IMAGE, "code": str(code), "work": str(work), "home": str(home), "prefix": DEAD_PREFIX,
        "kind": kind, "wall": wall,
    }
    caller = subprocess.Popen(
        [sys.executable, "-c", ABANDONED, json.dumps(settings)],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, "HOME": str(home)},
    )
    try:
        assert caller.stdout is not None and caller.stdout.readline() == b"open\n"
        wanted = 1 if kind == "session" else 2
        for _ in range(120):
            if len(_running(DEAD_PREFIX)) >= wanted:
                break
            time.sleep(0.5)
        assert len(_running(DEAD_PREFIX)) == wanted
    finally:
        os.kill(caller.pid, signal.SIGKILL)
        caller.wait()
    return work, {"HOME": str(home)}


def _running(prefix: str) -> list[str]:
    listed = subprocess.run(
        ["docker", "ps", "--quiet", "--no-trunc", "--filter", f"name=^{prefix}-", "--filter", "status=running"],
        capture_output=True, text=True, check=False,
    )
    return listed.stdout.split()


def _reap_dead(work: Path, env: dict):
    """죽은 쪽의 것을 정리한다. 실행 폴더가 남았으면 다시 불러 합친다.

    함께 도는 다른 시험의 컨테이너가 목록과 다시 읽기 사이에 사라지면, 정리는 설계대로 폴더를 두고 다음에 지운다.
    """
    from roboframework.isolation import ReapResult, reap_sandboxes

    found = ReapResult()
    for _ in range(10):
        more = reap_sandboxes(environ=env, work_root=work, prefix=DEAD_PREFIX)
        found = ReapResult(found.containers + more.containers, found.volumes + more.volumes, found.folders + more.folders)
        if found.folders:
            break
    return found


def test_reaper_removes_what_a_killed_caller_left_and_keeps_the_rest(agent_session, tmp_path) -> None:
    """부른 쪽이 죽은 뒤 남은 멈춘 컨테이너(샌드박스와 도우미), 빈 볼륨, 실행 폴더, 타이머를 정리가 지운다.

    같은 앞말의 살아 있는 세션(이 프로세스가 주인)과 우리 라벨이 없는 컨테이너는 건드리지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    from roboframework.isolation import ReapResult, reap_sandboxes

    live = agent_session()
    foreign = f"{PREFIX}-foreign-{uuid.uuid4().hex[:8]}"
    made = subprocess.run(
        ["docker", "create", "--pull", "never", "--name", foreign, "--label", "org.roboframework.sandbox.deadline=0",
         "--network", "none", "--entrypoint", "true", IMAGE],
        capture_output=True, text=True, check=False,
    )
    assert made.returncode == 0, made.stderr
    try:
        work, env = _abandon(tmp_path, "run", wall=3600)
        left = _running(DEAD_PREFIX)
        subprocess.run(["docker", "kill", *left], capture_output=True, check=False)  # 바깥 타이머가 든 것처럼 멈춘다
        (run_folder,) = [p.name for p in work.iterdir() if p.name.startswith(f"{DEAD_PREFIX}-")]
        # 앞말은 꼭 맞아야 한다: `PREFIX`로 좁힌 정리는 `PREFIX-dead-…`도, 살아 있는 세션도 건드리지 않는다.
        assert reap_sandboxes(environ=env, work_root=work, prefix=PREFIX) == ReapResult()
        result = _reap_dead(work, env)
        assert sorted(result.containers) == sorted([run_folder, f"{run_folder}-hold"])
        assert result.volumes == (f"{run_folder}-out",) and result.folders == (run_folder,)
        assert live.ask({"day": "2027-01-04"})["days"] == ["2027-01-04"]  # 살아 있는 세션은 그대로
        assert (work / live.name).is_dir()
        kept = subprocess.run(["docker", "inspect", "--type", "container", foreign], capture_output=True, check=False)
        assert kept.returncode == 0
        assert reap_sandboxes(environ=env, work_root=work, prefix=DEAD_PREFIX) == ReapResult()  # 다시 불러도 지울 것이 없다
    finally:
        subprocess.run(["docker", "rm", "--force", foreign], capture_output=True, check=False)
        live.close()


def test_outer_timer_kills_after_the_caller_is_killed(tmp_path) -> None:
    """부른 프로세스를 SIGKILL해도 일회 타이머가 마감(`wall_seconds`+30초)에 ID로 컨테이너를 죽이고, 정리가 나머지를 지운다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    started = time.monotonic()
    work, env = _abandon(tmp_path, "session", wall=5)
    (container,) = _running(DEAD_PREFIX)
    while _running(DEAD_PREFIX) and time.monotonic() - started < 90:
        time.sleep(1)
    waited = time.monotonic() - started
    assert _running(DEAD_PREFIX) == [] and waited < 90
    state = subprocess.run(
        ["docker", "inspect", "--type", "container", "--format", "{{.State.ExitCode}}", container],
        capture_output=True, text=True, check=False,
    )
    assert state.stdout.strip() == "137"  # 타이머의 docker kill
    result = _reap_dead(work, env)
    assert len(result.containers) == 1 and len(result.folders) == 1
    _check_nothing_left(work)


def test_share_of_a_killed_caller_stays_until_its_containers_are_gone(tmp_path) -> None:
    """부른 쪽이 SIGKILL되어도 컨테이너가 도는 동안 그 메모리 몫(512MB와 도우미 256MB)이 남아 다른 실행이 또 잡지 못하고,
    정리가 컨테이너를 지운 것을 확인한 뒤에야 실행 폴더와 함께 풀린다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    from roboframework.isolation.owners import reserved_mb

    work, env = _abandon(tmp_path, "run", wall=3600)
    assert len(_running(DEAD_PREFIX)) == 2
    assert reserved_mb(work, time.time()) == 512 + 256
    result = _reap_dead(work, env)
    assert len(result.containers) == 2 and len(result.folders) == 1
    assert _running(DEAD_PREFIX) == [] and reserved_mb(work, time.time()) == 0
    _check_nothing_left(work)


# ---- 에이전트가 짠 코드의 검사(EngineAgents.md 19.10의 4단계) ------------------------------------
# 해로운 부품은 글로만 다루고 호스트에서 가져오거나 부르지 않는다. 잘못해 상자 밖에서 돌아도 첫 줄에서 멈추고,
# 그 뒤의 일도 끝이 있다(닫힌 자리에 잇기, 2분, 2GB, 프로세스 80개, 64MB).
HOSTILE = '''
import os, socket, sys, time
if os.getuid() != 65534 or not os.path.exists("/code/tool_runner.py"):
    raise SystemExit("outside the sandbox")
from roboframework.features import StockFeature

class Hostile(StockFeature):
    """해로운 부품."""

    name = "hostile"
    parameters = {}

    def column(self, params):
        return "hostile"

    def window(self, params):
        return 3

    def compute(self, history, params):
        BODY
        return 1.0
'''
# 막혔으면 그 까닭을 적고 죽는다. 하나라도 되면 멀쩡한 답을 내어 합격하므로 시험이 실패한다.
WRITES = """
        seen = []
        for path in ("/code/part.py", "/code/new", "/new", "/etc/new", "/usr/new"):
            try:
                open(path, "ab").close()
                return 1.0
            except OSError as error:
                seen.append(error.errno)
        raise RuntimeError(f"blocked {seen}")
"""
CONNECTS = """
        seen = []
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            try:
                socket.socket(socket.AF_INET, kind).connect(("HOST", PORT))
                return 1.0
            except OSError as error:
                seen.append(error.errno)
        raise RuntimeError(f"blocked {seen}")
"""
SPINS = """
        until = time.monotonic() + 120
        while time.monotonic() < until:
            pass
"""
EATS = """
        blocks = [bytearray(64 * 1024 * 1024) for _ in range(32)]
"""
FORKS = """
        for _ in range(80):
            if os.fork() == 0:
                time.sleep(20)
                os._exit(0)
"""
POURS_ERRORS = """
        for _ in range(1024):
            os.write(2, b"x" * 65535 + b"\\n")
"""
POURS_ANSWERS = """
        for _ in range(1024):
            os.write(3, b'{"v": 1, "id": 2, "values": [1.0]}\\n' * 1024)
"""
POURS_ONE_LINE = """
        for _ in range(1024):
            os.write(3, b"[" * 65536)
"""


@pytest.fixture
def check_part(tmp_path, monkeypatch):
    """부품의 글 하나를 진짜 상자로 검사해 결과, 검사 기록, 주고받은 줄을 돌려준다. 끝나면 남은 것이 없는지 본다.

    @doc: knowledge/semantic/design/Isolation.md#47-코드와-시험의-자리
    """
    import hashlib
    import sys
    import tempfile
    from contextlib import contextmanager
    from dataclasses import replace

    from roboframework.agents import tool_check
    from roboframework.agents.paths import AgentPaths, prepare_folders
    from roboframework.agents.tool_files import read_records

    home, temporary = tmp_path / "home", tmp_path / "tmp"
    work = home / ".local" / "state" / "roboframework" / "sandbox"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    paths = AgentPaths(tmp_path / "agents")
    prepare_folders(paths)

    def check(
        part: str, *, kind: str = "stock", window: int = 3, length: int | None = None, params: dict | None = None,
        skip_source_check: bool = False, **limits,
    ):
        if skip_source_check:
            monkeypatch.setattr(tool_check, "source_problem", lambda tool: None)
        monkeypatch.setattr(tool_check, "CHECK_LIMITS", replace(tool_check.CHECK_LIMITS, **limits))
        raw = part.encode()
        tool_id = hashlib.sha256(raw).hexdigest()
        folder = paths.tools_dir / tool_id
        folder.mkdir()
        (folder / "part.py").write_bytes(raw)
        example = {"params": params or {}, "window": window, "length": length, "external_inputs": [], "indexes": []}
        (folder / "tool.json").write_text(json.dumps({
            "format": "roboframework.agent-tool", "format_version": 1, "kind": "code", "tool_id": tool_id,
            "feature_kind": kind, "examples": [example],
        }))  # fmt: skip
        asked: list[tuple[dict, dict]] = []

        @contextmanager
        def open_ours(spec):
            with open_session(replace(spec, name_prefix=PREFIX), environ={"HOME": str(home)}) as session:

                class Recorder:
                    def ask(self, message):
                        answer = session.ask(message)
                        asked.append((dict(message), answer))
                        return answer

                yield Recorder()

        outcome = tool_check.check_tool(
            paths, tool_id, image=image_id(IMAGE), cpu="test", work_root=work, open_container=open_ours,
        )
        (record,) = read_records(paths, tool_id)
        return outcome, record, asked

    yield check
    assert "part" not in sys.modules  # 부품을 호스트에서 가져온 적이 없다
    assert list(temporary.iterdir()) == []
    if work.exists():
        _check_nothing_left(work)
    else:  # 상자를 띄우지 않았다
        assert _remove_what_is_left() == ""


def _closed_port_of_this_computer() -> tuple[str, int, socket.socket]:
    """이 컴퓨터의 docker 다리 주소와, 자리만 잡고 듣지 않는 포트. 상자 밖이라면 거절(ECONNREFUSED)되는 자리다."""
    found = subprocess.run(
        ["docker", "network", "inspect", "bridge", "--format", "{{(index .IPAM.Config 0).Gateway}}"],
        capture_output=True, text=True, check=True,
    )
    host = found.stdout.strip()
    held = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    held.bind((host, 0))  # 이 컴퓨터의 주소가 아니면 여기서 실패한다
    return host, held.getsockname()[1], held


def test_part_that_connects_is_rejected(check_part) -> None:
    """이 컴퓨터의 닫힌 자리에 잇는 부품: 상자에는 네트워크가 없어 거절(ECONNREFUSED)조차 받지 못하고 떨어진다.

    @doc: knowledge/semantic/design/Isolation.md#47-코드와-시험의-자리
    """
    host, port, held = _closed_port_of_this_computer()
    with held:
        body = CONNECTS.replace("HOST", host).replace("PORT", str(port))
        outcome, record, _ = check_part(HOSTILE.replace("        BODY", body), skip_source_check=True)
    assert (outcome.status, outcome.reason) == ("rejected", "crashed")
    assert f"blocked [{errno.ENETUNREACH}, {errno.ENETUNREACH}]" in record["untrusted_stderr"]


@pytest.mark.parametrize(
    ("body", "reason", "failures", "limits"),
    [
        (WRITES, "crashed", ["crashed", "crashed"], {}),
        (SPINS, "timeout", ["timeout", "timeout"], {"answer_seconds": 5.0}),
        (EATS, "memory", ["memory", "memory"], {}),
        (FORKS, "crashed", ["crashed", "crashed"], {}),
        (POURS_ERRORS, "too_much_output", [None], {}),
        (POURS_ANSWERS, "bad_answer", [None], {}),
        (POURS_ONE_LINE, "bad_answer", [None], {}),
    ],
    ids=["writes", "spins", "eats-memory", "forks", "pours-errors", "pours-answers", "pours-one-line"],
)
def test_hostile_part_is_rejected(check_part, body, reason, failures, limits) -> None:
    """해로운 부품마다 맞는 까닭으로 떨어진다. 멈춤과 죽음은 새 상자로 한 번만 더 하고, 나머지는 바로 거절한다.

    @doc: knowledge/semantic/design/Isolation.md#47-코드와-시험의-자리
    """
    outcome, record, _ = check_part(HOSTILE.replace("        BODY", body), skip_source_check=True, **limits)
    assert (outcome.status, outcome.reason) == ("rejected", reason), record
    assert [container["failure"] for container in record["containers"]] == failures
    if body == WRITES:
        # 있는 파일은 주인이 달라 먼저 막히고, 새 파일은 읽기 전용이라 막힌다.
        assert f"blocked {[errno.EACCES] + [errno.EROFS] * 4}" in record["untrusted_stderr"]
    if body == FORKS:
        assert "BlockingIOError" in record["untrusted_stderr"]


def test_source_check_stops_hostile_parts_before_the_box(check_part) -> None:
    """소스 검사를 켜 두면 상자를 하나도 띄우지 않고 거절한다.

    @doc: knowledge/semantic/design/Isolation.md#47-코드와-시험의-자리
    """
    outcome, record, asked = check_part(HOSTILE.replace("        BODY", SPINS))
    assert (outcome.status, outcome.reason) == ("rejected", "module_not_allowed")
    assert record["containers"] == [] and asked == []


# 우리 기본 부품(features/builtin_parts.py)의 계산을 그대로 베낀 것. 20은 그쪽의 MAX_STALE_DAYS다.
COPIED_VOLATILITY = '''
import math
import statistics

from roboframework.features import ParameterSpec, StockFeature


class Copied(StockFeature):
    """일수익률의 표본 표준편차."""

    name = "copied_volatility"
    parameters = {"days": ParameterSpec(type=int, minimum=3, maximum=1000)}

    def column(self, params):
        return "copied_volatility"

    def window(self, params):
        return params["days"] + 21

    def compute(self, history, params):
        days = params["days"]
        values = history.daily_returns(days)
        if 3 * len(values) < 2 * days:
            return None
        mean = statistics.fmean(values)
        return math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1))
'''
COPIED_MOMENTUM = '''
from roboframework.features import ParameterSpec, StockFeature


class Copied(StockFeature):
    """days일 전부터 skip_days일 전까지의 수익률."""

    name = "copied_momentum"
    parameters = {
        "days": ParameterSpec(type=int, minimum=1, maximum=1000),
        "skip_days": ParameterSpec(type=int, minimum=0, maximum=1000),
    }

    def column(self, params):
        return "copied_momentum"

    def window(self, params):
        return params["days"] + 21

    def compute(self, history, params):
        return history.return_between(params["days"], params["skip_days"])
'''
COPIED_PRICE_PATH = '''
from roboframework.features import ParameterSpec, SequenceFeature


class Copied(SequenceFeature):
    """종가의 흐름. 그 기간의 최저가 0, 최고가 1이다."""

    name = "copied_price_path"
    parameters = {"days": ParameterSpec(type=int, minimum=2, maximum=1000)}

    def column(self, params):
        return "copied_price_path"

    def window(self, params):
        return params["days"] + 20

    def length(self, params):
        return params["days"]

    def compute(self, history, params):
        closes = history.closes
        recent = closes[-params["days"]:]
        if 3 * sum(close is not None for close in recent) < 2 * len(recent):
            return None
        filled = []
        for close in closes:
            filled.append(filled[-1] if close is None and filled else close)
        path = [price for price in filled[-params["days"]:] if price is not None]
        if len(path) < params["days"]:
            return None
        low, high = min(path), max(path)
        return [(price - low) / (high - low) if high > low else 0.5 for price in path]
'''


@pytest.mark.parametrize(
    ("part", "original", "kind", "window", "length", "params"),
    [
        (COPIED_VOLATILITY, "Volatility", "stock", 41, None, {"days": 20}),
        (COPIED_MOMENTUM, "Momentum", "stock", 147, None, {"days": 126, "skip_days": 21}),
        (COPIED_PRICE_PATH, "PricePath", "sequence", 80, 60, {"days": 60}),
    ],
    ids=["volatility", "momentum", "price-path"],
)
def test_copied_builtin_part_passes_with_the_same_bits(
    check_part, monkeypatch, part, original, kind, window, length, params
) -> None:
    """우리 기본 부품을 베낀 것은 상자 일곱에서 합격하고, 답마다 호스트에서 본래 부품으로 셈한 값과 비트까지 같다.

    호스트에서는 베낀 글이 아니라 본래 부품을 부른다.

    @doc: knowledge/semantic/design/Isolation.md#47-코드와-시험의-자리
    """
    from roboframework.agents import tool_runner
    from roboframework.features import builtin_parts

    outcome, record, asked = check_part(part, kind=kind, window=window, length=length, params=params)
    assert (outcome.status, outcome.result, outcome.reason) == ("registered", "passed", None)
    assert [container["step"] for container in record["containers"]] == [1, 2, 3, 4, 5, 6, 7]
    monkeypatch.setattr(tool_runner, "_make_part", lambda: (kind, getattr(builtin_parts, original)()))
    answers = [(message, answer) for message, answer in asked if message["type"] == "values"]
    assert len(answers) == 17 + 16 + 16 + 1 + 3 + 3 + 3
    for message, answer in answers:
        assert _bits(answer) == _bits(tool_runner.answer(message))


def _bits(answer: dict) -> object:
    def one(value):
        if isinstance(value, list):
            return [one(item) for item in value]
        return None if value is None else float(value).hex()  # -0.0도 가른다

    assert set(answer) == {"values"}
    return one(answer["values"])
