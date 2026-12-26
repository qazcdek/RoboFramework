"""주인 가르기와 메모리 자리 잡기(3.4, 3.5)를 임시 폴더로 본다. docker를 부르지 않는다.

@doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
"""

import json
import os
import sys
import threading
from pathlib import Path

import pytest

from roboframework.isolation import (
    SandboxUnavailable,
    claim_work_root,
    hold_work_root,
    owner_alive,
    owner_mark,
    read_owner,
    reserve_run,
)
from roboframework.isolation import owners
from roboframework.isolation.owners import reserved_mb

GB = 1024 * 1024 * 1024
NOW = 1_000_000.0


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "work"
    claim_work_root(root)
    return root


def _name(number: int, prefix: str = "rf-sandbox") -> str:
    return f"{prefix}-{number:032x}"


def test_owner_alive_needs_same_boot_pid_and_start() -> None:
    """주인은 세 칸이 모두 있고 부팅 ID와 그 pid의 시작 시각이 같을 때만 살아 있다(pid가 다시 쓰여도 틀리지 않음).

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    starts = {41: "777"}
    check = lambda mark: owner_alive(mark, boot="boot-a", start_of=starts.get)  # noqa: E731
    assert check("41:boot-a:777")
    assert not check("41:boot-b:777")  # 다시 켰다
    assert not check("42:boot-a:777")  # 그 pid가 없다
    assert not check("41:boot-a:778")  # 같은 pid에 다른 프로세스
    for bad in ("41:boot-a:", "41::777", ":boot-a:777", "x:boot-a:777", "0:boot-a:777", "41:boot-a", None, 41):
        assert not check(bad)
    assert not owner_alive("41:boot-a:777", boot="", start_of=starts.get)  # 지금의 부팅 ID를 모름


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="owner marks are read from Linux's /proc")
def test_owner_mark_of_this_process_is_alive() -> None:
    """이 프로세스의 주인 표시는 살아 있고, 없는 pid의 표시는 죽은 것이다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    mark = owner_mark()
    assert mark.startswith(f"{os.getpid()}:") and owner_alive(mark)
    pid, boot, start = mark.split(":")
    assert not owner_alive(f"{pid}:{boot}:{int(start) + 1}")


@pytest.mark.parametrize("present", ["nothing", "boot_only", "stat_only"])
def test_owners_are_not_guessed_without_proc(tmp_path, monkeypatch, present) -> None:
    """`/proc`가 없거나 한쪽만 읽히면 죽었다고 답하거나 빈 칸의 표시를 만들지 않고 `SandboxUnavailable`이다.

    꼴이 틀린 표시는 `/proc` 없이도 주인이 없는 것이고, 가짜를 둘 다 넘기면 `/proc`를 보지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#35-남은-컨테이너를-치우기
    """
    proc = tmp_path / "proc"
    if present == "boot_only":
        (proc / "sys/kernel/random").mkdir(parents=True)
        (proc / "sys/kernel/random/boot_id").write_text("boot-a\n")
    if present == "stat_only":
        (proc / str(os.getpid())).mkdir(parents=True)
        (proc / str(os.getpid()) / "stat").write_text(f"{os.getpid()} (py) " + " ".join(map(str, range(3, 53))))
    monkeypatch.setattr(owners, "_PROC", proc)
    for ask in (
        owner_mark,
        lambda: owner_mark(os.getpid()),
        lambda: owner_alive(f"{os.getpid()}:boot-a:22"),
        lambda: owner_alive("41:boot-a:777", boot="boot-a"),
        lambda: owner_alive("41:boot-a:777", start_of={41: "777"}.get),
    ):
        with pytest.raises(SandboxUnavailable, match="needs Linux"):
            ask()
    assert not owner_alive("41::") and not owner_alive(None)
    assert owner_alive("41:boot-a:777", boot="boot-a", start_of={41: "777"}.get)


def test_reserve_counts_runs_whose_folder_is_left(tmp_path) -> None:
    """실행 폴더가 남은 실행의 몫을 마감과 여유 60초까지 센다. 주인이 죽어도 센다(컨테이너가 아직 돌 수 있음).
    그 뒤, 읽지 못하는 것, 꼴이 아닌 이름은 세지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    root = _root(tmp_path)
    reserve_run(root, _name(1), owner={"deadline": int(NOW) + 60, "owner": "live"}, memory_mb=4096,
                available=-1, now=NOW)
    reserve_run(root, _name(2), owner={"deadline": int(NOW) - 61, "owner": "live"}, memory_mb=4096,
                available=-1, now=NOW)
    reserve_run(root, _name(3), owner={"deadline": int(NOW) + 60, "owner": "dead"}, memory_mb=1024,
                available=-1, now=NOW)
    reserve_run(root, _name(7), owner={"deadline": int(NOW) - 59, "owner": "dead"}, memory_mb=512,
                available=-1, now=NOW)
    broken = root / _name(4)
    broken.mkdir()
    (broken / "owner.json").write_text("{not json")
    odd = root / "not-a-run"
    odd.mkdir()
    (odd / "owner.json").write_text(json.dumps({"deadline": int(NOW) + 60, "owner": "live", "memory_mb": 9999}))
    assert reserved_mb(root, NOW) == 4096 + 1024 + 512
    assert reserved_mb(root, NOW + 2) == 4096 + 1024  # 마감과 여유가 지난 것(7)은 빠진다
    assert reserved_mb(root, NOW + 119) == 4096 + 1024 and reserved_mb(root, NOW + 120) == 0
    assert read_owner(root / _name(1))["memory_mb"] == 4096 and read_owner(broken) is None
    with pytest.raises(SandboxUnavailable, match="memory"):
        reserve_run(root, _name(5), owner={"deadline": int(NOW) + 60, "owner": "live"}, memory_mb=2561,
                    available=8192 * 1024 * 1024, now=NOW)
    assert not (root / _name(5)).exists()  # 거절하면 아무것도 남지 않는다
    made = reserve_run(root, _name(6), owner={"deadline": int(NOW) + 60, "owner": "live"}, memory_mb=2560,
                       available=8192 * 1024 * 1024, now=NOW)
    assert (made.root.stat().st_mode & 0o777) == 0o700 and (made.owner_file.stat().st_mode & 0o777) == 0o600


def test_concurrent_reservations_do_not_overcommit(tmp_path) -> None:
    """동시에 시작한 실행들이 함께 호스트의 메모리를 넘지 않는다. 12GB에 4GB 여덟이 몰리면 셋만 자리를 얻는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    root = _root(tmp_path)
    start = threading.Barrier(8)
    won: list[str] = []
    refused: list[str] = []

    def reserve(number: int) -> None:
        start.wait()
        try:
            reserve_run(root, _name(number), owner={"deadline": int(NOW) + 60, "owner": "live"}, memory_mb=4096,
                        available=12 * GB, now=NOW)
            won.append(_name(number))
        except SandboxUnavailable:
            refused.append(_name(number))

    threads = [threading.Thread(target=reserve, args=(number,)) for number in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert len(won) == 3 and len(refused) == 5
    assert reserved_mb(root, NOW) == 3 * 4096


def test_work_root_lock_excludes_other_holders(tmp_path) -> None:
    """작업 폴더의 잠금을 쥔 동안 다른 쪽의 자리 잡기는 기다린다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    root = _root(tmp_path)
    done = threading.Event()

    def reserve() -> None:
        reserve_run(root, _name(1), owner={"deadline": int(NOW) + 60, "owner": "live"}, memory_mb=1,
                    available=-1, now=NOW)
        done.set()

    with hold_work_root(root):
        worker = threading.Thread(target=reserve)
        worker.start()
        assert not done.wait(0.3)
    assert done.wait(5)
    worker.join(5)
    assert ((root / ".lock").stat().st_mode & 0o777) == 0o600
