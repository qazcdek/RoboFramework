"""실험에 쓰는 자료를 지문으로 고정하고 재현 전에 확인한다.

@doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
"""

import errno
import hashlib
import json
import os
import re
import stat
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from typing import BinaryIO

from roboframework.storage.files import StorageError
from roboframework.storage.flows import FlowDataset

_MARKET = "data/marketdata"
_FLOW = f"{_MARKET}/flow/KR"
_DAILY = "[0-9][0-9][0-9][0-9].parquet"
_MARKET_FILES = (
    f"{_MARKET}/daily_raw/KR/{_DAILY}",
    f"{_MARKET}/daily_raw/KR/provisional.json",
    f"{_MARKET}/daily_adjusted/KR/{_DAILY}",
    f"{_MARKET}/daily_adjusted/KR/state.json",
    f"{_MARKET}/index_daily/KR/[0-9A-Z]*.parquet",
    f"{_MARKET}/security_group/KR/groups.json",
    f"{_MARKET}/delisted/KR/delisted.csv",
    f"{_MARKET}/delisted/KR/delisted.json",
    f"{_MARKET}/backfill/KR/status.json",
)
_FLOW_FILES = tuple(
    f"{_FLOW}/{dataset.value}/{suffix}"
    for dataset in FlowDataset
    for suffix in ("progress.json", "[0-9][0-9][0-9][0-9]/[0-9A-Z][0-9A-Z].parquet")
)
_EXTRA = re.compile(
    r"(?:journal/[0-9]{6,}/(?:proposal\.json|result\.json|predictions\.parquet|lines\.jsonl)"
    r"|tool_columns/[0-9a-f]{64}\.jsonl)"
)
_SHA256 = re.compile(r"[0-9a-f]{64}")
_MANIFEST = "manifest.json"
_CHUNK_SIZE = 1024 * 1024

type _Stamp = tuple[int, int, int, int, int]


def _stamp(info: os.stat_result, *, live: bool) -> _Stamp:
    # 다른 사본이 보관 파일을 링크한 때에는 내용이 같아도 ctime이 바뀐다.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns if live else 0


def _regular_stamp(path: Path, *, live: bool = True) -> _Stamp:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise StorageError(f"{path} must be a regular file")
    return _stamp(info, live=live)


def _fingerprint(
    path: Path, stamp: _Stamp, copy_to: BinaryIO | None = None, *, live: bool = True
) -> str:
    digest = hashlib.sha256()
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as source:
        if _stamp(os.fstat(source.fileno()), live=live) != stamp:
            raise StorageError(f"experiment input changed while opening {path}")
        while block := source.read(_CHUNK_SIZE):
            digest.update(block)
            if copy_to is not None:
                copy_to.write(block)
        if _regular_stamp(path, live=live) != stamp:
            raise StorageError(f"experiment input changed while reading {path}")
    return digest.hexdigest()


def _market_sources(data_dir: Path, include_flows: bool) -> dict[str, Path]:
    if not data_dir.exists() and not data_dir.is_symlink():
        return {}
    if not data_dir.is_dir():
        raise StorageError(f"experiment data path is not a directory: {data_dir}")
    sources = {}
    for pattern in (*_MARKET_FILES, *(_FLOW_FILES if include_flows else ())):
        for path in data_dir.glob(pattern.removeprefix("data/")):
            relative = path.relative_to(data_dir)
            for parent in relative.parents:
                if parent.parts and (data_dir / parent).is_symlink():
                    raise StorageError(f"experiment data directory must not be a link: {data_dir / parent}")
            sources[f"data/{relative.as_posix()}"] = path
    return sources


def _document(files: Mapping[str, str]) -> bytes:
    return json.dumps(
        {"version": 1, "files": dict(files)}, sort_keys=True, separators=(",", ":")
    ).encode("utf-8") + b"\n"


def _directory(path: Path) -> None:
    if path.is_symlink():
        raise StorageError(f"experiment input directory must not be a link: {path}")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def _blob(folder: Path, source: Path, stamp: _Stamp, digest: str) -> Path:
    path = folder / digest
    if not path.exists():
        with NamedTemporaryFile(prefix=".input-", dir=folder) as temporary:
            if _fingerprint(source, stamp, temporary) != digest:
                raise StorageError(f"experiment input changed while copying {source}")
            temporary.flush()
            os.fchmod(temporary.fileno(), 0o444)
            os.fsync(temporary.fileno())
            try:
                os.link(temporary.name, path)
            except FileExistsError:
                pass
    if _fingerprint(path, _regular_stamp(path, live=False), live=False) != digest:
        raise StorageError(f"experiment input checksum does not match: {path}")
    return path


def _require_unchanged(
    data_dir: Path, include_flows: bool, market: Mapping[str, Path], stamps: Mapping[Path, _Stamp]
) -> None:
    if _market_sources(data_dir, include_flows) != market:
        raise StorageError(f"experiment data files changed while preparing {data_dir}")
    for path, stamp in stamps.items():
        if _regular_stamp(path) != stamp:
            raise StorageError(f"experiment input changed while preparing {path}")


def capture_inputs(
    store: Path, data_dir: Path, extra: Mapping[str, Path], *, include_flows: bool = False
) -> str:
    """고정한 시세와 참조 파일의 SHA-256을 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    for name in extra:
        if not _EXTRA.fullmatch(name):
            raise ValueError(f"invalid experiment input path: {name!r}")
    try:
        market = _market_sources(data_dir, include_flows)
        sources = {**market, **extra}
        stamps = {path: _regular_stamp(path) for path in sources.values()}
        files = {name: _fingerprint(path, stamps[path]) for name, path in sources.items()}
        manifest = _document(files)
        snapshot = hashlib.sha256(manifest).hexdigest()
        snapshots, blobs = store / "snapshots", store / "blobs"
        for folder in (store, snapshots, blobs):
            _directory(folder)
        final = snapshots / snapshot
        if final.exists() or final.is_symlink():
            verify_inputs(store, snapshot)
            _require_unchanged(data_dir, include_flows, market, stamps)
            return snapshot

        with TemporaryDirectory(prefix=".snapshot-", dir=snapshots) as temporary:
            staged = Path(temporary)
            (staged / _MARKET).mkdir(parents=True)
            found: dict[str, Path] = {}
            for name, digest in files.items():
                if digest not in found:
                    source = sources[name]
                    found[digest] = _blob(blobs, source, stamps[source], digest)
                target = staged / name
                target.parent.mkdir(parents=True, exist_ok=True)
                os.link(found[digest], target)
            pending = staged / _MANIFEST
            pending.write_bytes(manifest)
            pending.chmod(0o444)
            _require_unchanged(data_dir, include_flows, market, stamps)
            try:
                staged.rename(final)
            except OSError as error:
                if error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                    raise
                verify_inputs(store, snapshot)
        return snapshot
    except OSError as error:
        raise StorageError(f"cannot capture experiment inputs: {error}") from error


def _valid_path(name: object) -> bool:
    if not isinstance(name, str):
        return False
    if _EXTRA.fullmatch(name):
        return True
    path = PurePosixPath(name)
    return (
        name == path.as_posix()
        and path.parts[:2] == ("data", "marketdata")
        and ".." not in path.parts
        and any(
            len(path.parts) == len(PurePosixPath(pattern).parts) and path.match(pattern)
            for pattern in (*_MARKET_FILES, *_FLOW_FILES)
        )
    )


def _read_manifest(folder: Path, snapshot: str) -> dict[str, str]:
    path = folder / _MANIFEST
    stamp = _regular_stamp(path)
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    with os.fdopen(os.open(path, flags), "rb") as handle:
        if _stamp(os.fstat(handle.fileno()), live=True) != stamp:
            raise StorageError(f"experiment input manifest changed while opening {path}")
        content = handle.read()
    if _regular_stamp(path) != stamp or hashlib.sha256(content).hexdigest() != snapshot:
        raise StorageError(f"experiment input manifest checksum does not match: {path}")
    try:
        document = json.loads(content)
    except ValueError as error:
        raise StorageError(f"invalid experiment input manifest: {path}") from error
    files = document.get("files") if isinstance(document, dict) else None
    if (
        not isinstance(files, dict)
        or not all(_valid_path(name) and _is_digest(value) for name, value in files.items())
        or content != _document(files)
    ):
        raise StorageError(f"invalid experiment input manifest: {path}")
    return files


def _is_digest(value: object) -> bool:
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def _raise_walk_error(error: OSError) -> None:
    raise error


def verify_inputs(store: Path, snapshot: str) -> Path:
    """시세와 참조 파일 모두가 명세와 같음을 확인하고 사본 폴더를 준다.

    @doc: knowledge/semantic/design/Experiments.md#511-실험-환경-명세와-재현
    """
    if not _is_digest(snapshot):
        raise ValueError(f"invalid experiment input snapshot: {snapshot!r}")
    base = store / "snapshots"
    folder = base / snapshot
    if store.is_symlink() or base.is_symlink() or folder.is_symlink() or not folder.is_dir():
        raise StorageError(f"experiment input snapshot is missing or not a directory: {folder}")
    try:
        files = _read_manifest(folder, snapshot)
        if not (folder / _MARKET).is_dir():
            raise StorageError(f"experiment market data directory is missing: {folder}")
        found = {
            (parent / name).relative_to(folder).as_posix()
            for parent, _, names in folder.walk(on_error=_raise_walk_error)
            for name in names
        }
        if found != (files.keys() | {_MANIFEST}):
            raise StorageError(f"experiment input file list does not match: {folder}")
        for name, digest in files.items():
            path = folder / name
            if _fingerprint(path, _regular_stamp(path, live=False), live=False) != digest:
                raise StorageError(f"experiment input checksum does not match: {path}")
        return folder
    except OSError as error:
        raise StorageError(f"cannot verify experiment inputs: {error}") from error
