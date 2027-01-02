"""실행 폴더의 권한과 복사, 출력 폴더 읽기(7절 2단계와 4단계의 출력 읽기).

@doc: knowledge/semantic/design/Isolation.md#7-구현-단계와-시험
"""

import io
import json
import os
import stat
import tarfile
import threading
from pathlib import Path

import pytest

from roboframework.isolation import (
    RunFolder,
    SandboxOutputTooLarge,
    SandboxProtocolError,
    SandboxRefused,
    claim_work_root,
    pack_outputs,
    unpack_outputs,
)

NAMES = ("result.json", "*.safetensors", "*.npy")


def _mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def _code(tmp_path: Path) -> Path:
    code = tmp_path / "agent"
    (code / "pkg").mkdir(parents=True)
    (code / "main.py").write_text("print('hi')\n")
    (code / "pkg" / "model.py").write_text("X = 1\n")
    (code / "secret-link").symlink_to("/etc/passwd")
    os.mkfifo(code / "pipe")
    return code


def _create(tmp_path: Path, name: str = "run-1", **extra) -> RunFolder:
    source = tmp_path / "prices.parquet"
    source.write_bytes(b"PAR1")
    claim_work_root(tmp_path / "work")
    return RunFolder.create(
        tmp_path / "work",
        name,
        code_source=extra.pop("code_source", _code(tmp_path) if not (tmp_path / "agent").exists() else tmp_path / "agent"),
        inputs=extra.pop("inputs", {"prices.parquet": source}),
        owner={"name": name, "deadline": 1, "owner": "1::"},
    )


def test_run_folder_permissions(tmp_path) -> None:
    """실행 폴더는 0700, `in`·`code`는 0755와 0644이고 출력 폴더는 없다(출력은 볼륨).

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    folder = _create(tmp_path)
    assert _mode(folder.root) == 0o700
    assert _mode(folder.input_dir) == 0o755 and _mode(folder.code_dir) == 0o755
    assert _mode(folder.input_dir / "prices.parquet") == 0o644
    assert _mode(folder.code_dir / "main.py") == 0o644 and _mode(folder.code_dir / "pkg") == 0o755
    owner = json.loads(folder.owner_file.read_text())
    assert owner["name"] == "run-1" and _mode(folder.owner_file) == 0o600
    assert sorted(p.name for p in folder.root.iterdir()) == ["code", "in", "owner.json"]


def test_code_copy_skips_links_and_fifos(tmp_path) -> None:
    """코드 사본은 일반 파일과 폴더만 복사하고 링크와 FIFO는 따르지도 복사하지도 않는다.

    @doc: knowledge/semantic/design/Isolation.md#41-값
    """
    folder = _create(tmp_path)
    copied = sorted(str(p.relative_to(folder.code_dir)) for p in folder.code_dir.rglob("*"))
    assert copied == ["main.py", "pkg", "pkg/model.py"]


def test_code_copy_is_new_every_run(tmp_path) -> None:
    """실행마다 새 폴더에 복사하므로 앞 실행이 남긴 파일이 보이지 않고, 같은 이름은 거부한다.

    @doc: knowledge/semantic/design/Isolation.md#71-구현-때-볼-것
    """
    first = _create(tmp_path, "run-1")
    (first.code_dir / "left-behind.txt").write_text("x")
    second = _create(tmp_path, "run-2")
    assert not (second.code_dir / "left-behind.txt").exists()
    with pytest.raises(SandboxRefused):
        _create(tmp_path, "run-1")


def test_link_as_input_is_refused_and_folder_removed(tmp_path) -> None:
    """입력이 링크면 거부하고 만들던 실행 폴더를 지운다.

    @doc: knowledge/semantic/design/Isolation.md#32-막을-것과-막는-법
    """
    link = tmp_path / "link.parquet"
    link.symlink_to("/etc/passwd")
    with pytest.raises(SandboxRefused):
        _create(tmp_path, inputs={"prices.parquet": link})
    assert not (tmp_path / "work" / "run-1").exists()


def _out(tmp_path: Path) -> Path:
    out = tmp_path / "out"
    out.mkdir()
    return out


def _pack(out: Path, *, max_files: int = 16, file_bytes: int = 1 << 20, max_bytes: int = 1 << 20) -> bytes:
    stream = io.BytesIO()
    pack_outputs(str(out), NAMES, max_files, file_bytes, max_bytes, stream)
    return stream.getvalue()


def _unpack(data: bytes, *, max_files: int = 16, file_bytes: int = 1 << 20, max_bytes: int = 1 << 20):
    return unpack_outputs(io.BytesIO(data), names=NAMES, max_files=max_files, max_bytes=max_bytes, file_bytes=file_bytes)


def test_pack_takes_only_regular_files_directly_below(tmp_path) -> None:
    """도우미는 일반 파일만 꺼내고 FIFO, 링크, 하위 폴더, 무늬 밖 이름은 건너뛴다. FIFO에서 막히지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    out = _out(tmp_path)
    (out / "result.json").write_text('{"ok": 1}')
    os.mkfifo(out / "weights.npy")
    (out / "model.safetensors").symlink_to("/etc/passwd")
    (out / "sub.npy").mkdir()
    (out / "sub.npy" / "inner.npy").write_bytes(b"x")
    (out / "notes.txt").write_text("not listed")
    (out / ("y" * 250 + ".npy")).write_bytes(b"1")
    done = threading.Event()
    found: dict = {}

    def pack() -> None:
        found["value"] = _pack(out)
        done.set()

    threading.Thread(target=pack, daemon=True).start()
    assert done.wait(5), "packing blocked on the FIFO"
    archive = _unpack(found["value"])
    assert archive.outputs == {"result.json": b'{"ok": 1}', "y" * 250 + ".npy": b"1"}
    assert sorted(archive.skipped) == ["model.safetensors", "notes.txt", "sub.npy", "weights.npy"]
    assert archive.full is False


def test_pack_marks_limits_as_full(tmp_path) -> None:
    """항목 수, 파일 하나, 합계의 한도를 넘으면 도우미가 `full`로 적는다.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    out = _out(tmp_path)
    for index in range(5):
        (out / f"w{index}.npy").write_bytes(b"0" * 100)
    assert _unpack(_pack(out, max_files=4)).full
    assert _unpack(_pack(out, file_bytes=50)).full
    assert _unpack(_pack(out, max_bytes=300)).full
    archive = _unpack(_pack(out, max_bytes=500, file_bytes=100), max_bytes=500, file_bytes=100)
    assert len(archive.outputs) == 5 and not archive.full


def test_unpack_does_not_trust_the_archive(tmp_path) -> None:
    """도우미의 tar를 믿지 않는다: 링크, 하위 경로, 무늬 밖 이름, 겹친 이름, 메타 없음, 깨진 tar는 `SandboxProtocolError`, 한도 넘음은 `SandboxOutputTooLarge`.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """

    def archive(*members: tuple[str, bytes, bytes], meta: bool = True) -> bytes:
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as tar:
            for name, kind, data in members:
                info = tarfile.TarInfo(name)
                info.type = kind
                info.size = len(data) if kind == tarfile.REGTYPE else 0
                if kind == tarfile.SYMTYPE:
                    info.linkname = "/etc/passwd"
                tar.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
            if meta:
                data = json.dumps({"skipped": [], "free_bytes": 1 << 20, "free_inodes": 5}).encode()
                info = tarfile.TarInfo("meta/volume.json")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return stream.getvalue()

    for bad in (
        archive(("result.json", tarfile.SYMTYPE, b"")),
        archive(("../result.json", tarfile.REGTYPE, b"x")),
        archive(("sub/result.json", tarfile.REGTYPE, b"x")),
        archive(("run.py", tarfile.REGTYPE, b"x")),
        archive(("a.npy", tarfile.REGTYPE, b"x"), ("a.npy", tarfile.REGTYPE, b"y")),
        archive(("a.npy", tarfile.REGTYPE, b"x"), meta=False),
        b"not a tar at all" * 100,
    ):
        with pytest.raises(SandboxProtocolError):
            _unpack(bad)
    with pytest.raises(SandboxOutputTooLarge):
        _unpack(archive(("a.npy", tarfile.REGTYPE, b"x" * 200)), file_bytes=100)
    assert _unpack(archive(("a.npy", tarfile.REGTYPE, b"x"))).outputs == {"a.npy": b"x"}


def test_full_volume_is_reported(tmp_path) -> None:
    """볼륨의 남은 자리나 inode가 없으면 `full`이다(쓰다가 잘렸을 수 있다).

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    for meta, full in (
        ({"skipped": [], "free_bytes": 0, "free_inodes": 5}, True),
        ({"skipped": [], "free_bytes": 1 << 20, "free_inodes": 0}, True),
        ({"skipped": [], "free_bytes": 1 << 20, "free_inodes": 5}, False),
    ):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w") as tar:
            data = json.dumps(meta).encode()
            info = tarfile.TarInfo("meta/volume.json")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        assert _unpack(stream.getvalue()).full is full


def test_claim_work_root_only_accepts_folders_it_made(tmp_path) -> None:
    """작업 폴더는 도구가 만든 것(표시 파일)만 받고, 남의 폴더의 권한을 바꾸지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#34-작업-폴더와-출력-폴더의-권한
    """
    made = tmp_path / "state" / "sandbox"
    claim_work_root(made)
    assert _mode(made) == 0o700 and (made / ".roboframework-sandbox").is_file()
    claim_work_root(made)  # 다시 받아도 된다
    foreign = tmp_path / "foreign"
    foreign.mkdir(mode=0o755)
    foreign.chmod(0o755)
    with pytest.raises(SandboxRefused):
        claim_work_root(foreign)
    assert _mode(foreign) == 0o755
    made.chmod(0o750)
    with pytest.raises(SandboxRefused):
        claim_work_root(made)
    assert _mode(made) == 0o750


def test_output_names_are_limited_on_both_sides(tmp_path) -> None:
    """출력 이름은 영문자, 숫자, `._-`만이다. 도우미는 다른 이름을 꺼내지도 적지도 않고 수만 세며, 호스트는 그런 이름을 받지 않는다.

    @doc: knowledge/semantic/design/Isolation.md#46-자료를-넘기고-받는-형식
    """
    out = tmp_path / "out"
    out.mkdir()
    (out / "result.json").write_text("{}")
    for name in ("bad\nname.npy", "a b.npy", "가.npy", "x\x1b[31m.npy", "tab\t.txt"):
        (out / name).write_text("x")
    (out / "notes.txt").write_text("skip")
    stream = io.BytesIO()
    pack_outputs(str(out), NAMES, 16, 1 << 20, 1 << 20, stream)
    stream.seek(0)
    archive = unpack_outputs(stream, names=NAMES, max_files=16, max_bytes=1 << 20, file_bytes=1 << 20)
    assert archive.outputs == {"result.json": b"{}"} and archive.skipped == ("notes.txt",)
    with tarfile.open(fileobj=io.BytesIO(stream.getvalue())) as tar:
        meta = json.loads(tar.extractfile("meta/volume.json").read())
    assert meta["unnamed"] == 5

    def archive_with(name: str | None = None, skipped: list | None = None, unnamed: object = 0) -> bytes:
        data_stream = io.BytesIO()
        with tarfile.open(fileobj=data_stream, mode="w", format=tarfile.PAX_FORMAT) as tar:
            if name is not None:
                info = tarfile.TarInfo(name)
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
            body = {"skipped": skipped or [], "unnamed": unnamed, "free_bytes": 1 << 20, "free_inodes": 5}
            data = json.dumps(body).encode()
            info = tarfile.TarInfo("meta/volume.json")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        return data_stream.getvalue()

    for bad in (
        archive_with("a\nb.npy"),
        archive_with("가.npy"),
        archive_with(".."),
        archive_with(skipped=["evil\x1b]0;x\x07"]),
        archive_with(skipped=["a b"]),
        archive_with(unnamed=-1),
        archive_with(unnamed=True),
    ):
        with pytest.raises(SandboxProtocolError):
            _unpack(bad)
    assert _unpack(archive_with("w-1.npy", skipped=["notes.txt"], unnamed=2)).outputs == {"w-1.npy": b"x"}
