"""실행마다 새로 만드는 작업 폴더와, 도우미가 꺼낸 출력 읽기.

@doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
"""

import fnmatch
import json
import os
import shutil
import stat
import tarfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from .errors import SandboxOutputTooLarge, SandboxProtocolError, SandboxRefused
from .holder import META_NAME, OUTPUT_NAME

OWNER_FILE = "owner.json"
WORK_ROOT_MARKER = ".roboframework-sandbox"
# 볼륨의 남은 자리가 이보다 작으면 찬 것으로 본다(쓰다가 ENOSPC로 잘렸을 수 있다).
VOLUME_SLACK_BYTES = 64 * 1024
_META_BYTES = 1024 * 1024
_PRIVATE = 0o700
_SHARED_DIR = 0o755
_SHARED_FILE = 0o644


@dataclass(frozen=True)
class RunFolder:
    """한 번의 실행의 폴더. `root`는 0700이고, 그 아래 `in`과 `code`만 읽기 전용으로 붙인다.

    출력은 호스트 폴더가 아니라 크기를 정한 tmpfs 볼륨에 쓴다(3.4). `owner.json`(마감과 주인)은
    `root`에 두고 붙이지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """

    name: str
    root: Path

    @property
    def input_dir(self) -> Path:
        return self.root / "in"

    @property
    def code_dir(self) -> Path:
        return self.root / "code"

    @property
    def owner_file(self) -> Path:
        return self.root / OWNER_FILE

    @classmethod
    def create(
        cls,
        work_root: Path,
        name: str,
        *,
        code_source: Path,
        inputs: Mapping[str, Path] | None,
        owner: Mapping[str, object],
    ) -> "RunFolder":
        """`claim_work_root`로 받은 `work_root` 아래에 새 실행 폴더를 만들고 코드와 입력을 복사한다(`make`와 `fill`).

        같은 이름의 폴더가 있거나 원본을 읽지 못하면 `SandboxRefused`. 복사는 일반 파일과 폴더만 하고
        링크는 따르지 않는다.
        """
        folder = cls.make(work_root, name, owner)
        folder.fill(code_source=code_source, inputs=inputs)
        return folder

    @classmethod
    def make(cls, work_root: Path, name: str, owner: Mapping[str, object]) -> "RunFolder":
        """빈 실행 폴더(0700)와 `owner.json`만 만든다. 메모리 자리 잡기가 잠금 안에서 부른다(3.4).

        같은 이름의 폴더가 있으면 `SandboxRefused`.
        """
        root = work_root / name
        try:
            root.mkdir(mode=_PRIVATE)
        except FileExistsError as error:
            raise SandboxRefused(f"run folder already exists: {root}") from error
        folder = cls(name, root)
        try:
            os.chmod(root, _PRIVATE)
            folder.write_owner(owner)
        except BaseException:
            shutil.rmtree(root, ignore_errors=True)
            raise
        return folder

    def fill(self, *, code_source: Path, inputs: Mapping[str, Path] | None) -> None:
        """`in`과 `code`를 만들고 입력과 코드를 복사한다. 실패하면 실행 폴더를 지운다(자리도 풀림).

        원본을 읽지 못하면 `SandboxRefused`. 복사는 일반 파일과 폴더만 하고 링크는 따르지 않는다.
        """
        try:
            _shared_dir(self.input_dir)
            for input_name, source in (inputs or {}).items():
                _copy_file(Path(source), self.input_dir / input_name)
            _shared_dir(self.code_dir)
            _copy_tree(Path(code_source), self.code_dir)
        except OSError as error:
            shutil.rmtree(self.root, ignore_errors=True)
            raise SandboxRefused(f"cannot copy the code or inputs: {error}") from error
        except BaseException:
            shutil.rmtree(self.root, ignore_errors=True)
            raise

    def write_owner(self, owner: Mapping[str, object]) -> None:
        """마감과 주인을 적은 파일(주인만 읽고 씀)을 바꿔 쓴다."""
        temporary = self.root / f".{OWNER_FILE}.tmp"
        handle = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            json.dump(dict(owner), file)
        os.replace(temporary, self.owner_file)


@dataclass(frozen=True)
class OutputArchive:
    """꺼낸 출력. `full`은 볼륨이 찼거나 항목 수·크기 한도를 넘었다는 뜻이다(출력이 잘렸을 수 있음).

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """

    outputs: dict[str, bytes]
    skipped: tuple[str, ...]
    full: bool


def unpack_outputs(
    stream: BinaryIO,
    *,
    names: Collection[str],
    max_files: int,
    max_bytes: int,
    file_bytes: int,
) -> OutputArchive:
    """도우미가 보낸 tar를 읽는다. 풀어 쓰지 않고, 정한 이름의 일반 파일만 메모리로 받는다.

    도우미도 한도를 지키지만 믿지 않고 다시 본다. 이름은 `OUTPUT_NAME` 꼴만 받는다. 모양이 틀리면 `SandboxProtocolError`,
    항목 수나 크기가 한도를 넘으면 `SandboxOutputTooLarge`.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    taken: dict[str, bytes] = {}
    meta: dict | None = None
    total = 0
    try:
        with tarfile.open(fileobj=stream, mode="r|") as archive:
            for member in archive:
                if member.name == META_NAME and member.isreg() and meta is None:
                    if member.size > _META_BYTES:
                        raise SandboxProtocolError("output metadata too large")
                    meta = json.loads(_read_member(archive, member))
                    continue
                bad_name = not OUTPUT_NAME.match(member.name)
                if meta is not None or not member.isreg() or bad_name or member.name in taken:
                    raise SandboxProtocolError(f"unexpected archive member {member.name!r}")
                if not any(fnmatch.fnmatchcase(member.name, pattern) for pattern in names):
                    raise SandboxProtocolError(f"unexpected archive member {member.name!r}")
                if len(taken) >= max_files or member.size > file_bytes or total + member.size > max_bytes:
                    raise SandboxOutputTooLarge(f"outputs exceed their limits at {member.name!r}")
                taken[member.name] = _read_member(archive, member)
                total += member.size
    except (tarfile.TarError, EOFError, OSError, ValueError) as error:
        raise SandboxProtocolError(f"cannot read the output archive: {error}") from error
    if not isinstance(meta, dict):
        raise SandboxProtocolError("output archive has no metadata")
    skipped = meta.get("skipped", [])
    if not isinstance(skipped, list) or not all(isinstance(item, str) and OUTPUT_NAME.match(item) for item in skipped):
        raise SandboxProtocolError("bad skipped list in output metadata")
    unnamed = meta.get("unnamed", 0)
    if isinstance(unnamed, bool) or not isinstance(unnamed, int) or unnamed < 0:
        raise SandboxProtocolError("bad unnamed count in output metadata")
    full = (
        bool(meta.get("too_many"))
        or bool(meta.get("too_large"))
        or _number(meta, "free_bytes") < VOLUME_SLACK_BYTES
        or _number(meta, "free_inodes") < 1
    )
    return OutputArchive(taken, tuple(skipped), full)


def claim_work_root(work_root: Path) -> None:
    """작업 폴더를 이 도구가 만든 것만 받는다(3.4).

    없으면 0700으로 만들고 표시 파일을 둔다. 있으면 링크가 아닌 자기 폴더이고, 표시 파일이 있으며,
    다른 사용자에게 열려 있지 않아야 한다. 남의 폴더의 권한을 바꾸지 않고 `SandboxRefused`를 낸다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    work_root.parent.mkdir(parents=True, exist_ok=True)
    try:
        work_root.mkdir(mode=_PRIVATE)
    except FileExistsError:
        pass
    else:
        os.chmod(work_root, _PRIVATE)
        handle = os.open(work_root / WORK_ROOT_MARKER, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write("roboframework sandbox work root\n")
    info = os.lstat(work_root)
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise SandboxRefused(f"work_root is not a folder of this user: {work_root}")
    try:
        marker = os.lstat(work_root / WORK_ROOT_MARKER)
    except FileNotFoundError as error:
        raise SandboxRefused(f"work_root was not made by the sandbox tool: {work_root}") from error
    if not stat.S_ISREG(marker.st_mode) or marker.st_uid != os.getuid():
        raise SandboxRefused(f"work_root marker is not a regular file of this user: {work_root}")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise SandboxRefused(f"work_root is open to other users: {work_root}")


def _read_member(archive: tarfile.TarFile, member: tarfile.TarInfo) -> bytes:
    handle = archive.extractfile(member)
    if handle is None:
        raise SandboxProtocolError(f"cannot read archive member {member.name!r}")
    data = handle.read()
    if len(data) != member.size:
        raise SandboxProtocolError(f"archive member {member.name!r} is short")
    return data


def _number(meta: dict, key: str) -> int:
    value = meta.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise SandboxProtocolError(f"bad {key} in output metadata")
    return value


def _shared_dir(path: Path) -> None:
    path.mkdir()
    os.chmod(path, _SHARED_DIR)


def _copy_file(source: Path, target: Path) -> None:
    info = os.lstat(source)
    if not stat.S_ISREG(info.st_mode):
        raise SandboxRefused(f"input must be a regular file, not a link or folder: {source}")
    _copy_regular(source, target)


def _copy_tree(source: Path, target: Path) -> None:
    info = os.lstat(source)
    if stat.S_ISREG(info.st_mode):
        _copy_regular(source, target / source.name)
        return
    if not stat.S_ISDIR(info.st_mode):
        raise SandboxRefused(f"code source must be a regular file or folder: {source}")
    for entry in sorted(os.scandir(source), key=lambda item: item.name):
        mode = entry.stat(follow_symlinks=False).st_mode
        if stat.S_ISDIR(mode):
            _shared_dir(target / entry.name)
            _copy_tree(Path(entry.path), target / entry.name)
        elif stat.S_ISREG(mode):
            _copy_regular(Path(entry.path), target / entry.name)
        # 링크, FIFO, 장치는 복사하지 않는다.


def _copy_regular(source: Path, target: Path) -> None:
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    handle = os.open(source, flags)
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            raise SandboxRefused(f"not a regular file: {source}")
        out = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _SHARED_FILE)
        try:
            while chunk := os.read(handle, 1 << 20):
                os.write(out, chunk)
        finally:
            os.close(out)
        os.chmod(target, _SHARED_FILE)
    finally:
        os.close(handle)
