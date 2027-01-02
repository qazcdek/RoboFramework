"""다시 학습의 자식: 계산 잠금 기다리기, 환경, 새 세션으로 띄우기, 남은 자식 끝내기.

@doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
"""

import datetime as dt
import os
import signal
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

import fcntl

from roboframework.agents.env import BASE_ENV
from roboframework.agents.execute import CHILD_FIXED_ENV, ChildResult, hold_homework, run_child
from roboframework.agents.retrain_state import RetrainPlaces
from roboframework.agents.schedule import homework_wanted

_POLL = 30.0
_WANTED_EVERY = dt.timedelta(seconds=60)

# (명령, 환경, 물려줄 잠금, 끊을 시각, 비켜야 하는지, 띄운 세션 번호를 받는 곳) -> 결과
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
Learner = Callable[[Sequence[str], Mapping[str, str], Sequence[int], dt.datetime, Callable[[], bool],
                    Callable[[int], None]], ChildResult]


def child_env(environ: Mapping[str, str]) -> dict[str, str]:
    """다시 학습의 자식에게 넘길 환경: 기본 변수와 CPU로 못 박는 둘뿐이다. 다시 학습과 계좌의 폴더는 넘기지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    return {**{name: environ[name] for name in BASE_ENV if environ.get(name, "")}, **CHILD_FIXED_ENV}


def start_child(argv: Sequence[str], env: Mapping[str, str], fds: Sequence[int], deadline: dt.datetime,
                stop: Callable[[], bool], started: Callable[[int], None]) -> ChildResult:
    """자식을 새 세션으로 띄우는 처음 값의 Learner.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    return run_child(argv, env, fds, deadline, stop=stop, started=started)


def homework_waits(places: RetrainPlaces, now: Callable[[], dt.datetime]) -> bool:
    """숙제가 계산 잠금을 기다리는가. 숙제가 먼저다(6.3).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    return homework_wanted(places.homework_wanted, now())


def hold_compute(places: RetrainPlaces, until: dt.datetime, now: Callable[[], dt.datetime],
                 sleep: Callable[[float], None]) -> int | str:
    """until까지 계산 잠금을 기다려 쥔다. 기다리는 동안 `retrain.wanted`를 60초마다 새로 하고, 숙제가 기다리면 쥐지 않는다.
    쥐면 파일 기술자, 아니면 까닭(`no_compute_lock`, `homework_lock_missing`, `homework_lock_unusable`)이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    refreshed: dt.datetime | None = None
    try:
        while (moment := now()) < until:
            if refreshed is None or moment - refreshed >= _WANTED_EVERY:
                _want(places.retrain_wanted, moment)
                refreshed = moment
            if not homework_waits(places, now):
                held = hold_homework(places.homework_lock)
                if held != "homework_busy":
                    return held
            sleep(max(1.0, min(_POLL, (until - now()).total_seconds())))
        return "no_compute_lock"
    finally:
        places.retrain_wanted.unlink(missing_ok=True)


def _want(path: Path, moment: dt.datetime) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(descriptor)
    os.utime(path, (moment.timestamp(), moment.timestamp()))


def call_child(places: RetrainPlaces, month: str, learner: Learner, argv: Sequence[str], env: Mapping[str, str], lock: int,
               deadline: dt.datetime, now: Callable[[], dt.datetime], *,
               starting: Callable[[], None] | None = None) -> ChildResult | None:
    """그달의 `child.lock`을 물려 자식 하나를 띄운다. 앞의 자식이 아직 쥐고 있으면 띄우지 않고 None. starting은 잠금을 쥔 뒤,
    띄우기 바로 앞에 부른다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    folder = places.work(month)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # 앞의 자식이 살아 있으면 이 잠금을 물려 쥐고 있다. 한 폴더를 겹쳐 부르지 않는다.
    held = os.open(folder / "child.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return None
        os.ftruncate(held, 0)
        if starting is not None:
            starting()
        return learner(argv, env, (lock, held), deadline, lambda: homework_waits(places, now),
                       lambda session: note_session(held, session))
    finally:
        os.close(held)


def note_session(descriptor: int, session: int) -> None:
    """띄운 세션의 번호를 `child.lock`에 적는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    os.pwrite(descriptor, str(session).encode("ascii"), 0)


def end_leftovers(places: RetrainPlaces) -> None:
    """어느 달의 것이든 부른 쪽만 죽고 남은 자식을 모두 끝낸다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    for lock_file in sorted((places.root / "work").glob("*/child.lock")):
        end_leftover(lock_file)


def end_leftover(lock_file: Path) -> bool:
    """부른 쪽만 죽고 남은 배우기를 세션째 끝낸다. 끝냈으면 참. 그것이 얼어 있으면 계산 잠금을 영영 놓지 않기 때문이다.

    잠금(`child.lock`)은 우리가 띄운 자식만 물려 쥔다. 그 잠금이 쥐여 있으면 파일에 적힌 세션은 아직 우리의 것이다(무리가
    살아 있는 동안 운영체제가 그 번호를 다시 쓰지 않음). 비어 있으면 아무것도 끝내지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    try:
        descriptor = os.open(lock_file, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return False
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return False
        except BlockingIOError:
            text = os.read(descriptor, 32)
        if not text.isdigit() or int(text) <= 1:
            return False
        try:
            os.killpg(int(text), signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            return False
        return True
    finally:
        os.close(descriptor)
