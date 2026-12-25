"""출력 볼륨을 붙잡고 있다가 정한 일반 파일만 tar로 꺼내는 도우미.

샌드박스 이미지 안에서 `python -I -c <이 파일의 글>`로 돈다. 그래서 표준 라이브러리만 쓰고
우리 패키지를 가져오지 않는다. 호스트의 테스트는 `pack_outputs`를 임시 폴더에 그대로 부른다.

@doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
"""

import fnmatch
import io
import json
import os
import re
import stat
import sys
import tarfile
from collections.abc import Sequence
from typing import BinaryIO

READY = b"R"
META_NAME = "meta/volume.json"
# 꺼낼 출력의 이름: 영문자, 숫자, `._-`만, 1~255자, `.`과 `..`은 아님(4.6).
OUTPUT_NAME = re.compile(r"(?!\.\.?\Z)[A-Za-z0-9._-]{1,255}\Z")


def pack_outputs(
    folder: str,
    names: Sequence[str],
    max_files: int,
    file_bytes: int,
    max_bytes: int,
    stream: BinaryIO,
) -> None:
    """`folder` 바로 아래의 일반 파일 가운데 `names`의 무늬에 맞는 것을 tar로 `stream`에 쓴다.

    링크를 따르지 않고(`O_NOFOLLOW`), FIFO에서 막히지 않으며(`O_NONBLOCK`), 연 뒤 다시 본다.
    읽지 않은 항목, 항목 수, 볼륨의 남은 자리는 맨 끝의 `meta/volume.json`에 적는다. 이름이 `OUTPUT_NAME` 꼴이
    아닌 항목은 꺼내지도 이름을 적지도 않고 `unnamed`에 수만 센다.
    항목마다의 `OSError`(사라짐, 권한, 긴 이름)는 그 항목만 건너뛴다.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    meta: dict = {"entries": 0, "skipped": [], "unnamed": 0, "too_many": False, "too_large": False}
    with tarfile.open(fileobj=stream, mode="w|", format=tarfile.PAX_FORMAT) as archive:
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            entries = sorted(os.listdir(directory))
            meta["entries"] = len(entries)
            space = os.statvfs(directory)
            meta["free_bytes"] = space.f_bavail * space.f_frsize
            meta["free_inodes"] = space.f_favail
            if len(entries) > max_files:
                meta["too_many"] = True
                entries = []
            total = 0
            for name in entries:
                if not OUTPUT_NAME.match(name):
                    meta["unnamed"] += 1  # 이름을 옮기지 않는다(제어 문자 등)
                    continue
                if not any(fnmatch.fnmatchcase(name, pattern) for pattern in names):
                    meta["skipped"].append(name)
                    continue
                sent = _send(archive, directory, name, file_bytes, max_bytes - total)
                if sent is None:
                    meta["skipped"].append(name)
                elif sent < 0:
                    meta["too_large"] = True
                    break
                else:
                    total += sent
        finally:
            os.close(directory)
        data = json.dumps(meta).encode("utf-8")
        info = tarfile.TarInfo(META_NAME)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))


def main(argv: Sequence[str]) -> int:
    """준비 바이트를 쓰고, 표준 입력이 닫힐 때까지(샌드박스가 끝날 때까지) 기다린 뒤 꺼낸다.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    settings = json.loads(argv[1])
    out = sys.stdout.buffer
    out.write(READY)
    out.flush()
    sys.stdin.buffer.read()
    pack_outputs(
        settings["folder"], settings["names"], settings["max_files"],
        settings["file_bytes"], settings["max_bytes"], out,
    )
    out.flush()
    return 0


def _send(archive: tarfile.TarFile, directory: int, name: str, limit: int, room: int) -> int | None:
    """보낸 바이트 수, 건너뛰면 `None`, 한도를 넘으면 -1."""
    try:
        info = os.lstat(name, dir_fd=directory)
        if not stat.S_ISREG(info.st_mode):
            return None
        handle = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    except OSError:
        return None
    try:
        again = os.fstat(handle)
        if not stat.S_ISREG(again.st_mode) or again.st_ino != info.st_ino:
            return None
        if again.st_size > limit or again.st_size > room:
            return -1
        member = tarfile.TarInfo(name)
        member.size = again.st_size
        with os.fdopen(handle, "rb", closefd=False) as file:
            archive.addfile(member, file)
        return again.st_size
    except OSError:
        return None
    finally:
        os.close(handle)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
