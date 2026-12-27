"""docker 인자 만들기(7절 3단계). docker를 부르지 않는다.

@doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
"""

import os
import random
import string
from pathlib import Path

import pytest

from roboframework.isolation import (
    RunFolder,
    SandboxLimits,
    SandboxRefused,
    SandboxSpec,
    claim_work_root,
    clean_text,
    docker_create_args,
    holder_create_args,
    sandbox_labels,
    volume_create_args,
)

REPO = Path(__file__).resolve().parents[4]
LABELS = sandbox_labels(1_800_000_000, "42:boot:99")
VOLUME = "rf-sandbox-abc-out"


def _folder(tmp_path: Path, name: str = "rf-sandbox-abc") -> RunFolder:
    code = tmp_path / "agent"
    code.mkdir(exist_ok=True)
    (code / "main.py").write_text("pass\n")
    claim_work_root(tmp_path / "work")
    return RunFolder.create(tmp_path / "work", name, code_source=code, inputs=None, owner={})


def _spec(tmp_path: Path, **changes) -> SandboxSpec:
    values = {
        "image": "roboframework-collection:local",
        "command": ("python", "main.py"),
        "code_source": tmp_path / "agent",
        "work_root": tmp_path / "work",
    }
    values.update(changes)
    return SandboxSpec(**values)


def _option(args: list[str], flag: str) -> list[str]:
    return [args[index + 1] for index, value in enumerate(args) if value == flag]


def test_create_args_always_lock_down(tmp_path) -> None:
    """만든 인자는 네트워크 없음, 읽기 전용, 능력 버림, 새 권한 막기, init, 로그 없음, 65534, 한도를 늘 담는다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    folder = _folder(tmp_path)
    args = docker_create_args(_spec(tmp_path), folder, LABELS, VOLUME)
    assert args[:2] == ["docker", "create"]
    for pair in (
        ["--pull", "never"], ["--network", "none"], ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges"],
        ["--user", "65534:65534"], ["--log-driver", "none"], ["--runtime", "runc"],
        ["--pids-limit", "256"], ["--memory", "8192m"], ["--memory-swap", "8192m"], ["--cpus", "4"],
        ["--ulimit", f"fsize={1024 * 1024 * 1024}:{1024 * 1024 * 1024}"],
    ):
        assert pair in [args[i : i + 2] for i in range(len(args) - 1)], pair
    assert "--read-only" in args and "--init" in args and "--interactive" in args
    assert _option(args, "--name") == [folder.name]
    assert "/tmp:rw,nosuid,nodev,size=1024m,mode=1777" in _option(args, "--tmpfs")
    assert _option(args, "--label") == [f"{k}={v}" for k, v in LABELS.items()]
    real = os.path.realpath(folder.root)
    assert _option(args, "--mount") == [
        f"type=bind,source={real}/in,target=/in,readonly",
        f"type=bind,source={real}/code,target=/code,readonly",
        f"type=volume,source={VOLUME},target=/out",
    ]
    assert "-v" not in args and "--volume" not in args
    assert args[-3:] == ["python", "roboframework-collection:local", "main.py"]
    assert "--gpus" not in args and not any("NVIDIA" in part for part in args)


def test_gpu_only_when_asked_and_compute_only(tmp_path) -> None:
    """GPU는 `gpu=True`일 때만 `device=0`과 `compute` 능력으로 붙인다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    args = docker_create_args(_spec(tmp_path, limits=SandboxLimits(gpu=True)), _folder(tmp_path), LABELS, VOLUME)
    assert _option(args, "--gpus") == ["device=0"]
    assert "NVIDIA_DRIVER_CAPABILITIES=compute" in _option(args, "--env")


def test_volume_is_a_sized_tmpfs_with_labels() -> None:
    """출력 볼륨은 크기와 inode 수를 정한 tmpfs이고 65534의 0700이며 우리 라벨을 단다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    args = volume_create_args(VOLUME, SandboxLimits(output_mb=64, max_files=16, file_mb=64), LABELS)
    assert args[:3] == ["docker", "volume", "create"] and args[-1] == VOLUME
    assert _option(args, "--driver") == ["local"]
    assert _option(args, "--opt") == [
        "type=tmpfs", "device=tmpfs", "o=size=64m,nr_inodes=17,uid=65534,gid=65534,mode=0700",
    ]
    assert _option(args, "--label") == [f"{k}={v}" for k, v in LABELS.items()]
    for bad in ("-v", "Rf", "a,b", "a:b", ""):
        with pytest.raises(SandboxRefused):
            volume_create_args(bad, SandboxLimits(), LABELS)


def test_holder_mounts_the_volume_read_only(tmp_path) -> None:
    """도우미는 볼륨만 읽기 전용으로 붙이고, 네트워크 없이 65534로 `python -I`를 루트 폴더에서 돌린다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    args = holder_create_args(_spec(tmp_path), "rf-sandbox-abc-hold", VOLUME, LABELS)
    assert args[:2] == ["docker", "create"]
    assert _option(args, "--mount") == [f"type=volume,source={VOLUME},target=/out,readonly"]
    assert _option(args, "--user") == ["65534:65534"] and _option(args, "--network") == ["none"]
    assert _option(args, "--pull") == ["never"]
    assert _option(args, "--workdir") == ["/"] and "--read-only" in args and "--interactive" in args
    assert _option(args, "--runtime") == ["runc"] and _option(args, "--cpus") == ["1"]
    small = holder_create_args(
        _spec(tmp_path, runtime="runsc", limits=SandboxLimits(cpus=0.5)), "rf-sandbox-abc-hold", VOLUME, LABELS
    )
    assert _option(small, "--runtime") == ["runsc"] and _option(small, "--cpus") == ["0.5"]
    assert _option(args, "--label") == [f"{k}={v}" for k, v in LABELS.items()]
    image_at = args.index("roboframework-collection:local")
    assert args[image_at - 2 :image_at] == ["--entrypoint", "python"]
    assert args[image_at + 1 : image_at + 3] == ["-I", "-c"] and "def pack_outputs" in args[image_at + 3]
    assert '"folder": "/out"' in args[-1]


def test_clean_text_drops_control_characters() -> None:
    """믿지 않는 글에서 줄바꿈과 탭을 뺀 제어 문자와 방향 바꾸기 문자를 지운다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """
    assert clean_text(b"a\x1b[31mb\x07\tc\nd\xe2\x80\xaee\x00\xff") == "a[31mb\tc\nde\ufffd"


def test_mount_outside_the_run_folder_is_refused(tmp_path) -> None:
    """실행 폴더 밖을 가리키는 붙임(링크로 바꿔치기한 `code` 포함)은 인자를 만들기 전에 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    folder = _folder(tmp_path)
    for child in folder.code_dir.iterdir():
        child.unlink()
    folder.code_dir.rmdir()
    folder.code_dir.symlink_to("/var/run")
    with pytest.raises(SandboxRefused):
        docker_create_args(_spec(tmp_path), folder, LABELS, VOLUME)


_FORBIDDEN = ("--privileged", "docker.sock", "--network=host", "--pid", "--ipc", "--userns", "--cap-add", "-v", "--volume", "--volumes-from", "--device")


def _random_text(rng: random.Random, alphabet: str, low: int, high: int) -> str:
    return "".join(rng.choice(alphabet) for _ in range(rng.randint(low, high)))


def test_no_input_produces_forbidden_arguments(tmp_path) -> None:
    """속성 시험: 어떤 이미지, 명령, 한도, 라벨에서도 특권, Docker 소켓, 호스트 네트워크·PID, 저장소와 `private/`의 붙임이 나오지 않는다.

    이미지와 명령에 위험한 값을 넣어도, 붙임은 실행 폴더의 세 폴더뿐이고 명령 부분은 이미지 이름 뒤에만 온다.

    @doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
    """
    rng = random.Random(20261225)
    folder = _folder(tmp_path)
    real_root = os.path.realpath(folder.root)
    dangerous = ["--privileged", "-v", "/var/run/docker.sock:/var/run/docker.sock", "--network=host", "--pid=host", str(REPO), str(REPO / "private")]
    image_alphabet = string.ascii_lowercase + string.digits + "._/:-"
    for _ in range(500):
        command = tuple(rng.choice(dangerous + [_random_text(rng, string.printable.strip(), 1, 12)]) for _ in range(rng.randint(1, 5)))
        image = rng.choice(["roboframework-collection:local", "a" + _random_text(rng, image_alphabet, 0, 20)])
        limits = SandboxLimits(
            wall_seconds=rng.uniform(60, 10_000),
            memory_mb=rng.randint(4096, 65_536),
            tmp_mb=1,
            cpus=rng.uniform(0.1, 64),
            pids=rng.randint(1, 10_000),
            gpu=rng.random() < 0.5,
        )
        labels = sandbox_labels(rng.randint(0, 2**40), _random_text(rng, string.printable, 0, 30))
        spec = _spec(tmp_path, image=image, command=command, limits=limits, runtime=rng.choice(["runc", "runsc"]))
        args = docker_create_args(spec, folder, labels, VOLUME)
        image_at = len(args) - len(command)  # 명령의 첫 칸은 --entrypoint 값, 나머지는 이미지 뒤
        assert args[image_at] == image and args[image_at + 1 :] == list(command[1:])
        assert args[image_at - 2 : image_at] == ["--entrypoint", command[0]]
        options = args[: image_at - 2]
        for flag in _FORBIDDEN:
            assert not any(part == flag or part.startswith(flag + "=") for part in options), flag
        assert not any("docker.sock" in part for part in options)
        assert _option(options, "--network") == ["none"]
        mounts = _option(options, "--mount")
        assert len(mounts) == 3 and mounts[2] == f"type=volume,source={VOLUME},target=/out"
        for mount in mounts[:2]:
            assert mount.startswith("type=bind,") and mount.endswith(",readonly")
            source = mount.split("source=", 1)[1].split(",", 1)[0]
            assert os.path.dirname(source) == real_root
            assert not source.startswith(str(REPO))


def test_session_create_args_have_no_output_volume(tmp_path) -> None:
    """볼륨을 주지 않으면(세션, 4.3) `/out`을 붙이지 않고 `in`과 `code`만 읽기 전용으로 붙인다.

    @doc: knowledge/semantic/design/Isolation.md#43-하루치씩-묻는-세션
    """
    args = docker_create_args(_spec(tmp_path), _folder(tmp_path), LABELS, None)
    mounts = _option(args, "--mount")
    assert len(mounts) == 2 and all(mount.endswith(",readonly") for mount in mounts)
    assert not any("target=/out" in mount for mount in mounts)
