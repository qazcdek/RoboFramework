"""남은 것 치우기(7절 6단계)를 가짜 docker([FakeDocker])와 임시 작업 폴더로 본다. 진짜 docker를 부르지 않는다.

@doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
"""

import io
import json
import os
from collections.abc import Sequence
from pathlib import Path

import pytest

from roboframework.isolation import (
    CommandResult,
    ReapResult,
    SandboxUnavailable,
    claim_work_root,
    reap_sandboxes,
)
from roboframework.isolation import owners
from roboframework.isolation.__main__ import main
from roboframework.isolation.owners import reserved_mb
from roboframework.isolation.reaper import reap_quietly

LABEL = "org.roboframework.sandbox"
NOW = 1_000_000.0


def _labels(deadline: object = int(NOW) + 60, owner: str = "live", mark: str = "1") -> dict[str, str]:
    labels = {LABEL: mark, f"{LABEL}.owner": owner}
    if deadline is not None:
        labels[f"{LABEL}.deadline"] = str(deadline)
    return labels


def _run(number: int, prefix: str = "rf-sandbox") -> str:
    return f"{prefix}-{number:032x}"


def _live(mark: object) -> bool:
    return mark == "live"


class FakeDocker:
    """docker와 systemctl의 흉내. 컨테이너와 볼륨을 라벨과 함께 쥐고, 받은 명령을 모두 적는다.

    @doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
    """

    def __init__(self) -> None:
        self.containers: dict[str, dict] = {}
        self.volumes: dict[str, dict] = {}
        self.attached: set[str] = set()
        self.listed_anyway: list[str] = []  # 라벨 거르기를 지났다고 치는 ID(다시 읽어 걸러야 함)
        self.calls: list[list[str]] = []
        self.missing = False
        self.list_fails = False
        self.stuck: set[str] = set()  # docker rm가 실패하는 ID

    def add_container(self, container_id: str, name: str, labels: dict[str, str]) -> None:
        self.containers[container_id] = {"Name": f"/{name}", "Config": {"Labels": labels}}

    def add_volume(self, name: str, labels: dict[str, str]) -> None:
        self.volumes[name] = {"Name": name, "Labels": labels}

    def run(self, args: Sequence[str], timeout: float = 0) -> CommandResult:
        args = list(args)
        self.calls.append(args)
        if self.missing:
            raise FileNotFoundError("docker")
        if args[:2] == ["docker", "ps"]:
            if self.list_fails:
                return CommandResult(1, "", "Cannot connect to the Docker daemon\n")
            ours = [cid for cid, seen in self.containers.items() if seen["Config"]["Labels"].get(LABEL) == "1"]
            return CommandResult(0, "".join(f"{cid}\n" for cid in ours + self.listed_anyway))
        if args[:3] == ["docker", "inspect", "--type"]:
            seen = self.containers.get(args[-1])
            return CommandResult(0, json.dumps([seen])) if seen else CommandResult(1, "", "No such object\n")
        if args[:3] == ["docker", "rm", "--force"]:
            if args[-1] in self.stuck:
                return CommandResult(1, "", "removal of container is already in progress\n")
            return CommandResult(0) if self.containers.pop(args[-1], None) else CommandResult(1, "", "No such\n")
        if args[:3] == ["docker", "volume", "ls"]:
            if self.list_fails:
                return CommandResult(1, "", "Cannot connect to the Docker daemon\n")
            ours = [name for name, seen in self.volumes.items() if seen["Labels"].get(LABEL) == "1"]
            return CommandResult(0, "".join(f"{name}\n" for name in ours))
        if args[:3] == ["docker", "volume", "inspect"]:
            seen = self.volumes.get(args[-1])
            return CommandResult(0, json.dumps([seen])) if seen else CommandResult(1, "", "No such volume\n")
        if args[:3] == ["docker", "volume", "rm"]:
            if args[-1] in self.attached:
                return CommandResult(1, "", "volume is in use\n")
            return CommandResult(0) if self.volumes.pop(args[-1], None) else CommandResult(1, "", "No such\n")
        return CommandResult(0)

    def removed(self) -> list[str]:
        return [call[-1] for call in self.calls if call[:2] == ["docker", "rm"] or call[:3] == ["docker", "volume", "rm"]]


@pytest.fixture
def docker() -> FakeDocker:
    """빈 가짜 docker.

    @doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
    """
    return FakeDocker()


def _reap(tmp_path: Path, docker: FakeDocker, **extra) -> ReapResult:
    env = {"HOME": str(tmp_path / "home")}
    return reap_sandboxes(now=NOW, host=docker, environ=env, work_root=tmp_path / "work", alive=_live, **extra)


def test_only_our_stale_containers_are_removed(tmp_path, docker) -> None:
    """우리 라벨이 없는 것은 지우지 않고, 마감이 지났거나(라벨이 없거나 정수가 아님 포함) 주인이 없는 것만 지운다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    docker.add_container("a" * 64, _run(1), _labels(deadline=int(NOW) - 1))
    docker.add_container("b" * 64, f"{_run(1)}-hold", _labels(deadline=int(NOW) - 1))
    docker.add_container("c" * 64, _run(2), _labels())
    docker.add_container("d" * 64, _run(3), _labels(owner="dead"))
    docker.add_container("e" * 64, _run(4), _labels(deadline=None))
    docker.add_container("f" * 64, _run(5), _labels(deadline="soon"))
    docker.add_container("0" * 64, "someone-else", {"com.docker.compose.project": "x", f"{LABEL}.deadline": "0"})
    docker.add_container("2" * 64, "not-a-run-name", _labels(owner="dead"))  # 라벨이 있어도 이름 꼴이 아니면 둔다
    docker.add_container("1" * 64, _run(6), _labels(deadline=0, mark="0"))
    docker.listed_anyway = ["0" * 64, "1" * 64, "9" * 64]  # 거르기를 믿지 않고 다시 읽는다. 9…는 그 사이에 사라짐
    result = _reap(tmp_path, docker)
    assert sorted(result.containers) == sorted([_run(1), f"{_run(1)}-hold", _run(3), _run(4), _run(5)])
    assert sorted(docker.containers) == ["0" * 64, "1" * 64, "2" * 64, "c" * 64]
    assert set(docker.removed()) == {"a" * 64, "b" * 64, "d" * 64, "e" * 64, "f" * 64}
    stopped = [call[-1] for call in docker.calls if call[0] == "systemctl"]
    assert f"sandbox-kill-{_run(1)}.timer" in stopped and f"sandbox-kill-{_run(2)}.timer" not in stopped


def test_volumes_are_removed_without_force(tmp_path, docker) -> None:
    """볼륨은 우리 라벨과 볼륨 이름 꼴이 맞고 마감이 지났거나 주인이 없을 때만, `--force` 없이 지운다(붙은 것은 남음).

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    docker.add_volume(f"{_run(1)}-out", _labels(owner="dead"))
    docker.add_volume(f"{_run(2)}-out", _labels())
    docker.add_volume(f"{_run(3)}-out", _labels(deadline=int(NOW) - 5))
    docker.add_volume("precious-data", _labels(owner="dead"))
    docker.add_volume(f"{_run(4)}-out", _labels(owner="dead", mark="0"))
    docker.attached.add(f"{_run(3)}-out")
    result = _reap(tmp_path, docker)
    assert result.volumes == (f"{_run(1)}-out",)
    assert sorted(docker.volumes) == sorted([f"{_run(2)}-out", f"{_run(3)}-out", "precious-data", f"{_run(4)}-out"])
    assert all("--force" not in call for call in docker.calls if call[:3] == ["docker", "volume", "rm"])


def _folder(root: Path, name: str, owner: dict | str | None) -> Path:
    folder = root / name
    folder.mkdir(mode=0o700)
    (folder / "code").mkdir()
    if isinstance(owner, dict):
        (folder / "owner.json").write_text(json.dumps(owner))
    elif isinstance(owner, str):
        (folder / "owner.json").write_text(owner)
    return folder


def test_run_folders_left_without_containers(tmp_path, docker) -> None:
    """작업 폴더만 남은 것도 마감이 지났거나 주인이 없으면 지운다. 살아 있는 것, 꼴이 아닌 이름, 링크, 읽지 못하는 새 폴더는 둔다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    root = tmp_path / "work"
    claim_work_root(root)
    _folder(root, _run(1), {"deadline": int(NOW) - 1, "owner": "live", "memory_mb": 1})
    _folder(root, _run(2), {"deadline": int(NOW) + 60, "owner": "dead"})
    _folder(root, _run(3), {"deadline": int(NOW) + 60, "owner": "live"})
    _folder(root, _run(4), "{broken")
    old = _folder(root, _run(5), None)
    os.utime(old, (NOW - 7200, NOW - 7200))
    young = _folder(root, _run(6), None)
    os.utime(young, (NOW - 60, NOW - 60))
    _folder(root, "keep-me", {"deadline": 0, "owner": "dead"})
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_text("x")
    (root / _run(7)).symlink_to(outside)
    os.utime(root / _run(4), (NOW - 60, NOW - 60))
    result = _reap(tmp_path, docker)
    assert sorted(result.folders) == sorted([_run(1), _run(2), _run(5)])
    left = sorted(p.name for p in root.iterdir())
    assert left == sorted([".lock", ".roboframework-sandbox", _run(3), _run(4), _run(6), _run(7), "keep-me"])
    assert (outside / "precious").is_file()


def test_folders_only_in_our_work_root(tmp_path, docker) -> None:
    """작업 폴더가 없으면 만들지 않고, 이 도구의 표시가 없는 폴더 안은 보지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    assert _reap(tmp_path, docker) == ReapResult()
    assert not (tmp_path / "work").exists()
    foreign = tmp_path / "work"
    foreign.mkdir()
    _folder(foreign, _run(1), {"deadline": 0, "owner": "dead"})
    assert _reap(tmp_path, docker).folders == ()
    assert (foreign / _run(1)).is_dir() and not (foreign / ".lock").exists()


def test_prefix_narrows_everything(tmp_path, docker) -> None:
    """앞말을 주면 이름이 `<앞말>-`로 시작하는 컨테이너, 볼륨, 실행 폴더만 다룬다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    root = tmp_path / "work"
    claim_work_root(root)
    for number, prefix in ((1, "iso-test"), (2, "rf-sandbox"), (3, "iso-tester")):
        name = _run(number, prefix)
        docker.add_container(f"{number}" * 64, name, _labels(owner="dead"))
        docker.add_volume(f"{name}-out", _labels(owner="dead"))
        _folder(root, name, {"deadline": 0, "owner": "dead"})
    result = _reap(tmp_path, docker, prefix="iso-test")
    mine = _run(1, "iso-test")
    assert result == ReapResult((mine,), (f"{mine}-out",), (mine,))
    other = _run(4, "iso-test")
    docker.add_container("4" * 64, other, _labels(owner="dead"))
    docker.add_volume(f"{other}-out", _labels(owner="dead"))
    _folder(root, other, {"deadline": 0, "owner": "dead"})
    assert _reap(tmp_path, docker, prefix="iso") == ReapResult()  # `iso`는 `iso-test-…`를 치우지 않는다
    assert _reap(tmp_path, docker, prefix="iso-test") == ReapResult((other,), (f"{other}-out",), (other,))


@pytest.mark.parametrize("trouble", ["missing", "list_fails"])
def test_docker_unavailable_keeps_folders(tmp_path, docker, trouble) -> None:
    """docker를 부르지 못하거나 목록이 실패하면 컨테이너가 남았는지 모르므로 실행 폴더를 지우지 않고
    `SandboxUnavailable`을 낸다. docker가 돌아오면 다음 정리가 지운다.

    @doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
    """
    root = tmp_path / "work"
    claim_work_root(root)
    _folder(root, _run(1), {"deadline": 0, "owner": "dead"})
    setattr(docker, trouble, True)
    with pytest.raises(SandboxUnavailable):
        _reap(tmp_path, docker)
    assert (root / _run(1)).is_dir()
    assert reap_quietly(docker, {"HOME": str(tmp_path / "home")}, root, "rf-sandbox") is None  # 시작할 때는 경고만
    setattr(docker, trouble, False)
    assert _reap(tmp_path, docker).folders == (_run(1),)


def test_nothing_is_removed_where_owners_cannot_be_told(tmp_path, docker, monkeypatch) -> None:
    """`/proc`가 없는 곳(Mac)의 정리는 docker를 부르기 전에 멈춘다. 마감이 지난 것도, 실행 폴더도 그대로다. 명령줄은 1이다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    monkeypatch.setattr(owners, "_PROC", tmp_path / "no-proc")
    docker.add_container("a" * 64, _run(1), _labels(deadline=int(NOW) - 1))
    root = tmp_path / "work"
    claim_work_root(root)
    left = _folder(root, _run(2), {"deadline": int(NOW) + 60, "owner": "41:boot-a:777"})
    env = {"HOME": str(tmp_path / "home")}
    with pytest.raises(SandboxUnavailable, match="needs Linux"):
        reap_sandboxes(now=NOW, host=docker, environ=env, work_root=root)
    assert docker.calls == [] and left.is_dir()
    out, err = io.StringIO(), io.StringIO()
    assert main(["reap"], out=out, err=err) == 1 and "needs Linux" in err.getvalue()


def test_command_line_prints_removed_names_and_exit_codes(tmp_path) -> None:
    """`python -m roboframework.isolation reap`은 지운 것을 한 줄씩 쓰고, 실패하면 종료 코드 1이다.

    @doc: knowledge/semantic/design/Isolation.md#44-남은-것-치우기
    """
    asked: list[dict] = []

    def reap(**kwargs) -> ReapResult:
        asked.append(kwargs)
        return ReapResult(("c1",), ("c1-out",), ("c1",))

    out, err = io.StringIO(), io.StringIO()
    assert main(["reap", "--prefix", "iso-test"], reap=reap, out=out, err=err) == 0
    assert out.getvalue() == "container c1\nvolume c1-out\nfolder c1\n" and asked == [{"prefix": "iso-test"}]

    def broken(**kwargs) -> ReapResult:
        raise SandboxUnavailable("docker is not available")

    out, err = io.StringIO(), io.StringIO()
    assert main(["reap"], reap=broken, out=out, err=err) == 1
    assert out.getvalue() == "" and "docker is not available" in err.getvalue()


def test_folder_and_its_share_stay_until_the_container_is_gone(tmp_path, docker) -> None:
    """주인이 죽은 실행의 폴더(메모리 몫)는 그 컨테이너가 없어진 것을 확인한 뒤에만 지운다. `docker rm`이 실패하거나
    다시 읽지 못한 ID가 있으면 두고, 다음 정리에서 지운다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    root = tmp_path / "work"
    claim_work_root(root)
    dead = {"deadline": int(NOW) + 600, "owner": "dead", "memory_mb": 4096}
    _folder(root, _run(1), dead)
    _folder(root, _run(2), dead)
    docker.add_container("a" * 64, _run(1), _labels(deadline=int(NOW) + 600, owner="dead"))
    docker.add_container("b" * 64, f"{_run(2)}-hold", _labels(deadline=int(NOW) + 600, owner="dead"))
    docker.stuck.add("a" * 64)
    assert reserved_mb(root, NOW) == 2 * 4096  # 부른 쪽이 죽어도 컨테이너가 도는 동안 몫을 센다
    result = _reap(tmp_path, docker)
    assert result.containers == (f"{_run(2)}-hold",) and result.folders == (_run(2),)
    assert (root / _run(1)).is_dir() and reserved_mb(root, NOW) == 4096
    docker.stuck.clear()
    docker.listed_anyway = ["9" * 64]  # 다시 읽지 못한 ID: 사라졌는지 가를 수 없다
    result = _reap(tmp_path, docker)
    assert result.containers == (_run(1),) and result.folders == ()
    docker.listed_anyway = []
    assert _reap(tmp_path, docker).folders == (_run(1),)
    assert reserved_mb(root, NOW) == 0


def test_live_run_folder_is_kept_with_its_container(tmp_path, docker) -> None:
    """살아 있는 실행은 컨테이너도 폴더도 두고, 다른 실행의 컨테이너가 남은 것이 폴더 지우기를 막지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    root = tmp_path / "work"
    claim_work_root(root)
    _folder(root, _run(1), {"deadline": int(NOW) + 60, "owner": "live", "memory_mb": 1})
    _folder(root, _run(2), {"deadline": 0, "owner": "dead", "memory_mb": 1})
    docker.add_container("a" * 64, _run(1), _labels())
    result = _reap(tmp_path, docker)
    assert result == ReapResult((), (), (_run(2),))
    assert (root / _run(1)).is_dir() and "a" * 64 in docker.containers
