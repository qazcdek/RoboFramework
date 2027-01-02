"""격리 실행의 한도, 실행 요청, 작업 폴더 검사, 호스트에서만 부르기(7절 1단계).

@doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
"""

import os
from pathlib import Path

import pytest

from roboframework.isolation import (
    SandboxLimits,
    SandboxRefused,
    SandboxSpec,
    SandboxUnavailable,
    check_work_root,
    default_work_root,
    protected_paths,
    require_host,
)

REPO = Path(__file__).resolve().parents[4]


def _env(tmp_path: Path, **extra: str) -> dict[str, str]:
    return {"HOME": str(tmp_path / "home"), **extra}


def _spec(tmp_path: Path, **changes) -> SandboxSpec:
    values = {
        "image": "roboframework-collection:local",
        "command": ("python", "main.py"),
        "code_source": tmp_path / "code",
        "work_root": tmp_path / "home" / ".local" / "state" / "roboframework" / "sandbox",
    }
    values.update(changes)
    return SandboxSpec(**values)


@pytest.mark.parametrize(
    "change",
    [
        {"wall_seconds": 0},
        {"wall_seconds": -1},
        {"wall_seconds": float("nan")},
        {"memory_mb": 0},
        {"memory_mb": 1.5},
        {"pids": True},
        {"cpus": float("inf")},
        {"answer_seconds": 2000},
        {"file_mb": 4096},
        {"tmp_mb": 9000},
        {"output_mb": 7500, "file_mb": 1024},
        {"gpu": 1},
    ],
)
def test_limits_reject_zero_negative_and_inconsistent_values(change) -> None:
    """한도는 양수이고 서로 맞아야 한다(답 한도 ≤ 벽시계, 파일 하나 ≤ 합계, tmpfs < 메모리).

    @doc: knowledge/semantic/design/Isolation.md#33-처음-값초안
    """
    with pytest.raises(ValueError):
        SandboxLimits(**change)


def test_default_limits_match_the_document() -> None:
    """처음 값이 3.3의 표와 같다.

    @doc: knowledge/semantic/design/Isolation.md#33-처음-값초안
    """
    limits = SandboxLimits()
    assert (limits.wall_seconds, limits.answer_seconds, limits.memory_mb, limits.cpus) == (1800, 60, 8192, 4)
    assert (limits.pids, limits.tmp_mb, limits.output_mb, limits.file_mb) == (256, 1024, 2048, 1024)
    assert (limits.max_files, limits.stdout_kb, limits.gpu) == (16, 1024, False)


@pytest.mark.parametrize(
    "change",
    [
        {"image": "--privileged"},
        {"image": "img name"},
        {"image": ""},
        {"command": ()},
        {"command": ["python"]},
        {"command": ("python", "")},
        {"runtime": "host"},
        {"name_prefix": "Bad_Prefix"},
        {"name_prefix": "-x"},
        {"inputs": {"../escape": Path("/etc/passwd")}},
        {"inputs": {".hidden": Path("/etc/passwd")}},
        {"outputs": ("sub/result.json",)},
        {"outputs": ("result\n.json",)},
        {"outputs": ("[ab].npy",)},
        {"outputs": ("re sult.json",)},
        {"outputs": ()},
        {"outputs": ["result.json"]},
    ],
)
def test_spec_refuses_values_that_could_become_docker_options(tmp_path, change) -> None:
    """이미지 이름, 명령, 런타임, 앞말, 입력 이름이 옵션이나 경로 바깥으로 새지 않게 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """
    with pytest.raises(SandboxRefused):
        _spec(tmp_path, **change)


def test_default_work_root_is_under_xdg_state(tmp_path) -> None:
    """기본 작업 폴더는 `${XDG_STATE_HOME:-~/.local/state}/roboframework/sandbox`다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    env = _env(tmp_path)
    assert default_work_root(env) == tmp_path / "home" / ".local" / "state" / "roboframework" / "sandbox"
    env["XDG_STATE_HOME"] = str(tmp_path / "state")
    assert default_work_root(env) == tmp_path / "state" / "roboframework" / "sandbox"


def test_default_work_root_is_accepted(tmp_path) -> None:
    """기본 작업 폴더와 그 아래 폴더는 받는다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    env = _env(tmp_path)
    root = default_work_root(env)
    assert check_work_root(root, env) == Path(os.path.realpath(root))
    assert check_work_root(root / "nested", env) == Path(os.path.realpath(root / "nested"))


def test_work_root_refuses_home_root_and_relative(tmp_path) -> None:
    """홈 폴더 자신, 그 위, `/`, 상대 경로를 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    env = _env(tmp_path)
    for bad in (tmp_path / "home", tmp_path, Path("/"), Path("relative/sandbox")):
        with pytest.raises(SandboxRefused):
            check_work_root(bad, env)


def test_work_root_refuses_overlap_with_protected_places(tmp_path) -> None:
    """저장소, `private/`, 데이터 폴더, 계좌 폴더, 키 파일과 어느 쪽으로든 겹치면 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    data = tmp_path / "data"
    trading = tmp_path / "home" / "trading"
    key = tmp_path / "home" / "keys" / "secrets.key"
    env = _env(
        tmp_path,
        ROBOFRAMEWORK_DATA_DIR=str(data),
        ROBOFRAMEWORK_TRADING_DIR=str(trading),
        ROBOFRAMEWORK_SECRETS_KEY_FILE=str(key),
    )
    bad = [
        REPO / "sandbox",
        REPO / "private" / "sandbox",
        REPO,
        data / "sandbox",
        tmp_path,  # 데이터 폴더를 담는다
        trading / "x",
        tmp_path / "home" / "keys",  # 키 파일을 담는다
        tmp_path / "home" / ".config",  # 기본 키 파일(secrets.key)을 담는다
    ]
    for path in bad:
        with pytest.raises(SandboxRefused):
            check_work_root(path, env)
    assert REPO in protected_paths(env) and REPO / "private" in protected_paths(env)


def test_work_root_symlink_into_the_repository_is_refused(tmp_path) -> None:
    """링크로 저장소를 가리키는 작업 폴더는 진짜 경로로 보아 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    env = _env(tmp_path)
    link = tmp_path / "home" / "sandbox-link"
    link.parent.mkdir(parents=True)
    link.symlink_to(REPO / "private")
    with pytest.raises(SandboxRefused):
        check_work_root(link, env)


def test_work_root_refuses_characters_that_break_mounts(tmp_path) -> None:
    """`--mount`의 값을 가를 수 있는 쉼표나 쌍점이 든 작업 폴더를 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    env = _env(tmp_path)
    for bad in ("sand,box", "sand:box", "sand\nbox"):
        with pytest.raises(SandboxRefused):
            check_work_root(tmp_path / "home" / bad, env)


def test_inside_a_container_is_refused(tmp_path) -> None:
    """컨테이너 표시 파일이나 `container` 환경 변수가 있으면 docker를 부르기 전에 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#1-범위와-원칙
    """
    marker = tmp_path / ".dockerenv"
    require_host({}, markers=(marker,))
    marker.touch()
    with pytest.raises(SandboxUnavailable):
        require_host({}, markers=(marker,))
    with pytest.raises(SandboxUnavailable):
        require_host({"container": "podman"}, markers=())
