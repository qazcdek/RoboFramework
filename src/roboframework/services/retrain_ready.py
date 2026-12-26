"""다시 학습의 두 살핌을 켜기 앞의 점검: 폴더, 권한, 잠금 파일, 휴장일, 관문, 남은 디스크, GPU를 배우지 않고 본다.

파일을 만들거나 고치지 않고 잠금을 쥐지 않는다. 단위가 받을 환경과 같은 것만 본다.

@doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
"""

import datetime as dt
import json
import os
import shlex
import shutil
import stat
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.services.agent_schedule import EXIT_BAD_ENV, EXIT_FAILED, EXIT_OK, RETRAIN_JOB, job_environment

if TYPE_CHECKING:
    from roboframework.agents.retrain_state import RetrainPlaces

_KST = dt.timezone(dt.timedelta(hours=9))
# 시세 폴더에서 학습이 읽지 않아 사본에 들지 않는 큰 종류. 모르는 종류는 센다(모자라게 어림하지 않게).
_NOT_COPIED = frozenset({"minute", "minute_log", "realtime"})
_GPU_SECONDS = 20
_MARKS = {"ok": "됨", "note": "알림", "problem": "문제"}


@dataclass(frozen=True)
class Found:
    """점검 한 줄. state는 `ok`, `note`(켜도 되지만 알아 둘 것), `problem`(고치고 켤 것)이다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """

    name: str
    state: str
    detail: str


def seen_gpus() -> str:
    """`nvidia-smi -L`이 말하는 GPU, 없거나 답하지 않으면 그 까닭. 계산은 시키지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    try:
        done = subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True, check=False, timeout=_GPU_SECONDS)
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"보이지 않음({type(error).__name__})"
    names = [line.split(" (UUID", 1)[0].strip() for line in done.stdout.splitlines() if line.strip()]
    return ", ".join(names) if done.returncode == 0 and names else "보이지 않음"


def check_retrain(environ: Mapping[str, str], *, now: dt.datetime, gpus: Callable[[], str] = seen_gpus) -> list[Found]:
    """단위가 받을 환경(job_environment)으로 자리와 잠금과 디스크를 본다. 켜지 않았거나 자리가 틀리면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    from roboframework.agents.errors import AgentRefused
    from roboframework.agents.retrain_state import RETRAIN_DIR_ENV, RetrainPlaces

    try:
        places = RetrainPlaces.from_env(job_environment(RETRAIN_JOB, environ))
    except AgentRefused as error:
        raise ValueError(str(error)) from None
    if places is None:
        raise ValueError(f"{RETRAIN_DIR_ENV} is not set, so the retraining is off")
    found = [_own_folder("다시 학습 폴더", places.root)]
    for name, folder in (("시세 폴더", places.data_dir / "marketdata"), ("시도 기록 폴더", places.journal_dir),
                         ("운용 시도 폴더", places.allocation_dir), ("에이전트 폴더", places.agents_dir)):
        found.append(_readable(name, folder))
    found.append(_readable("연구 설정 파일", places.settings_file, is_file=True))
    found += [_given("매매 계좌 폴더", places.trading_dir, "달의 판정을 하지 못한다"),
              _given("1층 확인 장부 폴더", places.confirmation_dir, "모든 날로 배운 1층이면 달의 판정을 하지 못한다"),
              _given("홀드아웃 장부 폴더", places.holdout_dir, "모든 날로 배운 1층이면 달의 판정을 하지 못한다")]
    found += [_holidays(places, now), _gate(places, now)]
    found.append(_lock_file("계산 잠금", places.homework_lock, missing=None))
    lock_folder = places.retrain_wanted.parent
    folder = _own_folder("다시 학습 잠금의 폴더", lock_folder)
    found.append(folder)
    if folder.state == "ok":
        from roboframework.agents.allocation_run import RETRAIN_LOCK_NAME

        found.append(_lock_file("다시 학습 잠금", lock_folder / RETRAIN_LOCK_NAME, missing="아직 없음. 첫 밤에 만든다"))
    found.append(_disk(places))
    found.append(Found("GPU", "note", f"{gpus()}. 다시 학습은 CPU로만 배워 GPU를 쓰지 않는다"))
    return found


def run_check(environ: Mapping[str, str], *, now: dt.datetime, as_json: bool = False,
              say: Callable[[str], None] = print, gpus: Callable[[], str] = seen_gpus) -> int:
    """점검한 줄을 찍는다. 문제가 없으면 0, 있으면 1, 켜지 않았거나 자리가 틀리면 2.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    try:
        found = check_retrain(environ, now=now, gpus=gpus)
    except ValueError as error:
        say(f"refused: {error}")
        return EXIT_BAD_ENV
    is_ready = all(item.state != "problem" for item in found)
    if as_json:
        say(json.dumps({"ready": is_ready, "items": [asdict(item) for item in found]}, ensure_ascii=False))
    else:
        lines = [f"다시 학습의 살핌: {'켤 수 있음' if is_ready else '고칠 것이 있음'}"]
        say("\n".join([*lines, *(f"  [{_MARKS[item.state]}] {item.name}: {item.detail}" for item in found)]))
    return EXIT_OK if is_ready else EXIT_FAILED


def _own_folder(name: str, folder: Path) -> Found:
    # 다시 학습이 쓰는 폴더. 없으면 첫 밤에 700으로 만들므로 만들 수 있는지만 본다.
    try:
        info = folder.lstat()
    except FileNotFoundError:
        parent = _existing(folder)
        if parent != folder.parent:
            return Found(name, "problem", f"{folder}의 바로 위 폴더가 없다. 경로를 본다")
        if not os.access(parent, os.W_OK | os.X_OK):
            return Found(name, "problem", f"{folder}가 없고 이 사용자가 만들 수 없다")
        return Found(name, "ok", f"{folder}: 아직 없음. 첫 밤에 만든다")
    except OSError as error:
        return Found(name, "problem", f"{folder}를 볼 수 없다({type(error).__name__})")
    if not stat.S_ISDIR(info.st_mode):
        return Found(name, "problem", f"{folder}가 폴더가 아니거나 링크다")
    if info.st_uid != os.getuid() or not os.access(folder, os.R_OK | os.W_OK | os.X_OK):
        return Found(name, "problem", f"{folder}의 주인이 이 사용자가 아니거나 쓸 수 없다(주인 {info.st_uid})")
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        return Found(name, "problem", f"{folder}가 남에게 열려 있다({mode:o}). chmod 700 {shlex.quote(str(folder))}")
    return Found(name, "ok", str(folder))


def _readable(name: str, path: Path, *, is_file: bool = False) -> Found:
    if not (os.path.isfile(path) if is_file else os.path.isdir(path)):
        return Found(name, "problem", f"{path}가 없다")
    if not os.access(path, os.R_OK if is_file else os.R_OK | os.X_OK):
        return Found(name, "problem", f"{path}를 이 사용자가 읽을 수 없다")
    return Found(name, "ok", str(path))


def _given(name: str, folder: Path | None, without: str) -> Found:
    return Found(name, "note", f"주지 않음. {without}") if folder is None else _readable(name, folder)


def _holidays(places: "RetrainPlaces", now: dt.datetime) -> Found:
    from roboframework.agents.compute import read_holidays

    name = "휴장일 파일"
    if places.holidays_file is None:
        return Found(name, "problem", "주지 않음. 어느 해도 몰라 배우지 않는다")
    try:
        known = read_holidays(places.holidays_file)
    except ValueError as error:
        return Found(name, "problem", str(error))
    # 배우는 밤은 이번 달과 지난달의 해를 다 알아야 한다. 다음 달의 밤까지 본다.
    today = now.astimezone(_KST).date()
    first = today.replace(day=1)
    years = {(first - dt.timedelta(days=1)).year, today.year, (first + dt.timedelta(days=31)).year}
    if missing := sorted(years - set(known)):
        return Found(name, "problem", f"{', '.join(map(str, missing))}년이 없다. 그해가 드는 밤에는 배우지 않는다")
    return Found(name, "ok", str(places.holidays_file))


def _gate(places: "RetrainPlaces", now: dt.datetime) -> Found:
    from roboframework.agents.retrain_state import closed_gate

    reason = closed_gate(places, None, now)
    if reason is None:
        return Found("관문", "ok", "1층과 2층의 통과 표시가 있다")
    return Found("관문", "note", f"닫힘({reason}). 켜도 배우지 않고 정한 밤에 잠금만 쥔다")


def _lock_file(name: str, path: Path, *, missing: str | None) -> Found:
    # 쥐어 보지 않는다. 잠깐이라도 쥐면 그 순간의 숙제나 실행기가 못 쥔다.
    try:
        descriptor = os.open(path, os.O_RDWR | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        if missing is not None:
            return Found(name, "ok", f"{path}: {missing}")
        return Found(name, "problem", f"{path}가 없다. 숙제 서비스가 뜰 때 만든다(18.3). 그때까지 배우지 않는다")
    except OSError as error:
        return Found(name, "problem", f"{path}를 열 수 없다({type(error).__name__}). 주인과 권한을 본다")
    try:
        is_file = stat.S_ISREG(os.fstat(descriptor).st_mode)
    finally:
        os.close(descriptor)
    return Found(name, "ok", str(path)) if is_file else Found(name, "problem", f"{path}가 보통 파일이 아니다")


def _disk(places: "RetrainPlaces") -> Found:
    name = "남은 디스크"
    size = 0
    try:
        for kind in (places.data_dir / "marketdata").iterdir():
            if kind.name in _NOT_COPIED or not kind.is_dir():
                continue
            size += sum(path.stat().st_size for path in kind.rglob("*") if path.is_file())
        free = shutil.disk_usage(_existing(places.root)).free
    except OSError as error:
        return Found(name, "problem", f"셀 수 없다({type(error).__name__})")
    text = f"{_gib(free)} 남음, 사본은 많아야 {_gib(size)}이고 그 두 배가 있어야 한다"
    return Found(name, "ok" if free >= 2 * size else "problem", text)


def _existing(path: Path) -> Path:
    # path나 그 위에서 있는 첫 폴더.
    while not os.path.exists(path) and path != path.parent:
        path = path.parent
    return path


def _gib(size: int) -> str:
    return f"{size / 1024**3:.1f} GiB"
