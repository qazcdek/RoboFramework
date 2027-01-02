"""다시 학습의 자료: 저녁 일봉이 끝났는지, 지난달 끝까지 갖춰졌는지, 그달 내내 쓰는 사본 하나.

@doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
"""

import datetime as dt
import errno
import hashlib
import json
import os
import shutil
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import read_json
from roboframework.market import Market
from roboframework.storage.backfill import read_backfill_status
from roboframework.storage.daily_bars import AdjustedDailyBarStore, RawDailyBarStore
from roboframework.storage.files import StorageError
from roboframework.storage.reference_data import IndexCloseStore, SecurityGroupStore

# 결정하는 날에 거래된 종목 가운데 수정주가가 있어야 하는 몫(목표 명령의 `stale_adjusted`와 같음).
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
ADJUSTED_COVERAGE = 0.99
_FIRST_YEAR = 2016
_MARKET = Market.KR
_KST = dt.timezone(dt.timedelta(hours=9))
_EVENING = dt.time(20, 30)
_STATE_MAX_BYTES = 16 * 1024 * 1024
_TRIES = 5
_CHUNK = 1024 * 1024
# 학습이 읽는 것. 원주가와 수정주가는 해마다의 파일이라 2016년부터만 뜬다.
_YEARLY = ("daily_raw", "daily_adjusted")
_WHOLE = ("index_daily", "security_group", "delisted", "backfill")


class CopyProblem(Exception):
    """사본을 뜨지 못한 까닭(`disk`, `data_changing`).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def evening_done(data_dir: Path, day: dt.date, now: dt.datetime) -> bool:
    """수집 서비스의 상태에 day 20:30의 저녁 일봉(`daily_raw_kis`)을 마쳤다고 적혀 있는가. 없거나 읽지 못하거나 지금보다
    늦은 시각이면 거짓.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    try:
        state = read_json(data_dir / "services" / "collection" / "state.json", _STATE_MAX_BYTES)
        slot = dt.datetime.fromisoformat(state["jobs"]["daily_raw_kis"]["completed_slot"])
        return dt.datetime.combine(day, _EVENING, _KST) <= slot <= now
    except (AgentFileError, KeyError, TypeError, ValueError):
        return False


def data_problem(data_dir: Path, last: dt.date, early_start: dt.date) -> str | None:
    """last(지난달의 마지막 거래일)까지 배울 자료가 갖춰지지 않은 까닭, 갖춰졌으면 None: 원주가 없음(`raw_missing`),
    아직 임시 값(`raw_provisional`), KOSPI 종가 없음(`index_missing`), 거래된 보통주의 수정주가가 ADJUSTED_COVERAGE보다
    적음(`adjusted_missing`), 2020년 앞의 폐지 종목이 채워지지 않음(`delisted_missing`), 읽지 못함(`data_unreadable`).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    try:
        raw = RawDailyBarStore(data_dir)
        if not raw.stored_days(_MARKET, last, last):
            return "raw_missing"
        if raw.provisional_days(_MARKET, last, last):
            return "raw_provisional"
        if not IndexCloseStore(data_dir).read(_MARKET, "KOSPI", last, last):
            return "index_missing"
        groups = SecurityGroupStore(data_dir).read(_MARKET)
        traded = {item for item in raw.read_bars(_MARKET, last, last) if groups.get(item.symbol) == "ST"}
        adjusted = AdjustedDailyBarStore(data_dir).read_bars(_MARKET, last, last)
        if not traded or len(traded & adjusted.keys()) < ADJUSTED_COVERAGE * len(traded):
            return "adjusted_missing"
        status = read_backfill_status(data_dir, _MARKET)
        if status is None or status.survivors_only or status.first_day > early_start:
            return "delisted_missing"
    except (StorageError, OSError, ValueError):
        return "data_unreadable"
    return None


def external_datasets(experiment: Mapping[str, object]) -> tuple[str, ...]:
    """1층의 실험이 읽는 시세 밖의 자료(투자자별 매매, 공매도, 신용, 대차)의 이름.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    from roboframework.backtest.external import EXTERNAL_COLUMNS
    from roboframework.models.experiment import experiment_from_json

    names = experiment_from_json(json.dumps(experiment)).external_inputs
    return tuple(sorted({EXTERNAL_COLUMNS[name].dataset.value for name in names}))


def copy_size(data_dir: Path, datasets: Iterable[str]) -> int:
    """뜰 사본의 크기(바이트). 켜기 앞의 점검도 이것으로 본다. 파일을 열지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    return sum(mark[0] for mark in _marks(data_dir, datasets).values())


def disk_is_enough(size: int, free: int) -> bool:
    """남은 디스크가 사본을 뜨기에 넉넉한가(두 배, 3.2).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    return free >= 2 * size


def copy_data(data_dir: Path, target: Path, datasets: Iterable[str], *,
              free_bytes: Callable[[Path], int] | None = None) -> dict[str, str]:
    """학습이 읽는 파일만 target에 뜨고 파일마다의 SHA-256을 준다(자리는 자료 폴더 기준). 뜨는 사이 원본의 크기나 고친
    시각이 달라진 파일은 다시 뜬다. 남은 디스크가 사본의 두 배보다 적으면 `disk`, 원본이 계속 바뀌면 `data_changing`의
    CopyProblem이다. 다 뜬 뒤에만 target이 생긴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    datasets = tuple(datasets)
    part = target.with_name(target.name + ".part")
    for old in (part, target):
        if old.exists():
            shutil.rmtree(old)
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    marks = _marks(data_dir, datasets)
    free = (free_bytes or (lambda path: shutil.disk_usage(path).free))(target.parent)
    if not disk_is_enough(sum(mark[0] for mark in marks.values()), free):
        raise CopyProblem("disk")
    copied: dict[str, tuple[int, int, int]] = {}
    digests: dict[str, str] = {}
    try:
        for _ in range(_TRIES):
            for name in [name for name in marks if copied.get(name) != marks[name]]:
                digests[name] = _copy_file(data_dir / name, part / name)
            copied = marks
            marks = _marks(data_dir, datasets)
            if marks == copied:
                break
        else:
            raise CopyProblem("data_changing")
    except FileNotFoundError:  # 뜨는 사이에 사라졌다.
        raise CopyProblem("data_changing") from None
    except OSError as error:
        if error.errno in (errno.ENOSPC, errno.EDQUOT):  # 뜨는 사이에 디스크가 찼다.
            raise CopyProblem("disk") from None
        raise
    for name in digests.keys() - marks.keys():
        (part / name).unlink()
        del digests[name]
    os.replace(part, target)
    return digests


def copy_is_intact(target: Path, files: Mapping[str, str]) -> bool:
    """사본의 파일이 적어 둔 SHA-256과 모두 같고 더해진 파일이 없는가.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    try:
        found = {str(path.relative_to(target)) for path in target.rglob("*") if path.is_file() and path.name != ".lock"}
        return found == set(files) and all(_digest(target / name) == files[name] for name in files)
    except OSError:
        return False


def _marks(data_dir: Path, datasets: Iterable[str]) -> dict[str, tuple[int, int, int]]:
    # 뜰 파일마다의 크기, 고친 시각, inode(바꿔치기로 쓰므로 새 파일이면 달라진다).
    market = data_dir / "marketdata"
    paths: list[Path] = []
    for kind in _YEARLY:
        folder = market / kind / _MARKET.value
        paths += [path for path in folder.glob("[0-9][0-9][0-9][0-9].parquet") if int(path.stem) >= _FIRST_YEAR]
        paths += folder.glob("*.json")
    for folder in [market / kind / _MARKET.value for kind in _WHOLE] + \
                  [market / "flow" / _MARKET.value / name for name in datasets]:
        paths += [path for path in folder.rglob("*") if path.is_file()]
    found = {}
    for path in sorted(paths):
        if path.name.startswith("."):  # 잠금과 쓰다 만 임시 파일
            continue
        info = path.stat()
        found[str(path.relative_to(data_dir))] = (info.st_size, info.st_mtime_ns, info.st_ino)
    return found


def _copy_file(source: Path, target: Path) -> str:
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    digest = hashlib.sha256()
    with source.open("rb") as reader, target.open("wb") as writer:
        while chunk := reader.read(_CHUNK):
            digest.update(chunk)
            writer.write(chunk)
        writer.flush()
        os.fsync(writer.fileno())
    return digest.hexdigest()


def _digest(path: Path) -> str:
    with path.open("rb") as reader:
        return hashlib.file_digest(reader, "sha256").hexdigest()
