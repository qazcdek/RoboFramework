"""한 달마다의 다시 학습의 살핌(단계 4). 밤(20:55)에는 바꾸기를 하고, 정한 밤이면 `retrain.lock`을 정한 길이로 쥔 채 관문과
자료를 보고 사본 하나로 `deploy-policy`를 불러 밤을 넘겨 잇고 검사한다. 저녁(18:10)에는 모델들을 함께 굴리고, 바꾸기와 지난달의 판정을 한다.

LLM이 없는 믿는 코드다. `ROBOFRAMEWORK_RETRAIN_DIR`이 없으면 꺼져 있고, `ROBOFRAMEWORK_RETRAIN_SWAP`이 `auto`가 아니면 판정해
알리기만 하고 저절로 바꾸지 않는다. 등록된 정책이 없거나 관문이 닫혔어도 잠금은 같은 길이로 쥔다(에이전트가 쥔 길이로
짐작하지 못하게).

    python -m roboframework.agents.retrain night
    python -m roboframework.agents.retrain evening
    python -m roboframework.agents.retrain register <deploy 폴더> [--holdout-warm-start] [--confirm <지문 앞 16자>]
    python -m roboframework.agents.retrain rollback

@doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
"""

import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from roboframework.agents.allocation_run import EXIT_PAUSED, EXIT_REFUSED, hold_retrain_lock
from roboframework.agents.compute import is_market_day
from roboframework.agents.errors import AgentError, AgentFileError, AgentRefused
from roboframework.agents.execute import OVERRUN_SECONDS, ChildResult, Terminated
from roboframework.agents.files import file_lock, read_json
from roboframework.agents.retrain_change import Changes, ask_rollback, check_at, register
from roboframework.agents.retrain_child import (
    Learner,
    call_child,
    child_env,
    end_leftovers,
    hold_compute,
    homework_waits,
    start_child,
)
from roboframework.agents.retrain_data import (
    CopyProblem,
    copy_data,
    copy_is_intact,
    data_problem,
    evening_done,
    external_datasets,
)
from roboframework.agents.retrain_shadow import roll_models
from roboframework.agents.retrain_state import (
    LAST_DATA_NIGHT,
    NIGHTS,
    MonthState,
    Registered,
    RetrainNight,
    RetrainPlaces,
    closed_gate,
    drop_copy,
    end_month,
    read_month,
    read_registered,
    retrain_night,
    tell_change,
    tell_once,
    tidy_months,
    write_month,
)

# 걸음의 어림(초): 바퀴 하나(예측 묶음 하나는 더 짧음)와, 바퀴를 다 마친 뒤의 갈리는 정도 재기. 재 본 값이 아니다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
STEP_SECONDS: Mapping[str, int] = {"round": 4 * 60, "divergence": 15 * 60}
# 부른 뒤 첫 걸음까지 시세를 여는 어림(초).
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
OPENING_SECONDS = 3 * 60
# 남은 메모리가 이보다 적으면 배우지 않는 문턱과, 씨앗을 둘씩 배우는 문턱(바이트).
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
MEMORY_TO_LEARN = 10 * 10**9
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
MEMORY_FOR_ALL = 14 * 10**9
# 같은 걸음에서 이만큼 죽으면 그달은 건너뛴다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
DEATHS = 3
# 20:55보다 이만큼(분)까지 일찍 불리면 끝내지 않고 창이 열리기를 기다린다. 저녁의 살핌은 그 앞에 끝난다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
EARLY_MINUTES = 10
# 늦게라도 올 수 있어 창의 끝까지 기다리는 자료의 탈. 그 밖의 탈은 사람이 고쳐야 하므로 그 밤을 그만둔다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
LATE_DATA = frozenset({"evening_unfinished", "raw_missing", "raw_provisional", "index_missing", "adjusted_missing",
                       "data_changing"})
# 검사(4절)가 창에 들어야 하는 어림(초). 재 본 값이 아니다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
CHECK_SECONDS = 25 * 60
# 보고에 크게 적는 문턱: 씨앗이 갈리는 정도가 쓰던 정책의 몇 배, 두 정책의 비중의 평균 차이.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
WIDE_GAP = 2.0
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
BIG_CHANGE = 0.5
# 견줌 하나를 부르는 데 남아 있어야 하는 메모리(바이트). 잰 값은 약 3.5GB다.
# @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
MEMORY_TO_COMPARE = 6 * 10**9
_KST = dt.timezone(dt.timedelta(hours=9))
_OPENS = dt.time(20, 55)
# 저녁의 계산은 저녁 일봉(20:30)이 시세 파일을 쓰기 앞에 끝낸다.
_EVENING_ENDS = dt.time(20, 25)
# 함께 굴리기는 이때까지만 해 요청과 판정에 한 시간을 남긴다. 늦게 불렸으면 부른 때부터 이만큼이다.
_ROLLING_ENDS = dt.time(19, 25)
_LATE_ROLLING = dt.timedelta(minutes=30)
# 다른 부름(잠들었다 깨어 늦은 저녁의 살핌)이 물러나기를 기다리는 길이.
_BUSY_WAIT = dt.timedelta(minutes=10)
_DATA_POLL = dt.timedelta(minutes=5)
_POLL = 30.0
_DEPLOY_MAX_BYTES = 16 * 1024 * 1024


@dataclass
class NightReport:
    """밤 하나의 결과: `retrain.lock`을 쥐었는지, 달의 단계, 배우지 못한 까닭.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """

    night: RetrainNight | None
    result: str
    locked: bool = False
    stage: str | None = None
    problem: str | None = None


def deploy_command(places: RetrainPlaces, state: MonthState, registered: Registered, *, stop_at: dt.datetime,
                   parallel: int) -> list[str]:
    """부를 명령 `python -m roboframework.experiments deploy-policy …`. 설정, 씨앗, 바퀴, 1층은 등록된 정책의 것이고 달라지는
    것은 자료의 끝뿐이다. 이 명령은 홀드아웃 장부를 열지 않지만 인자가 꼭 필요해, 장부가 아닌 없는 자리를 준다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    work = places.work(state.month)
    return [
        sys.executable, "-m", "roboframework.experiments", "deploy-policy", str(registered.trial),
        "--rounds", str(registered.rounds), "--seed-count", str(len(registered.seeds)),
        "--data-dir", str(work / "data"), "--journal-dir", str(places.journal_dir),
        "--settings", str(places.settings_file), "--allocation-dir", str(places.allocation_dir),
        "--policy-dir", str(registered.test_folder.parent), "--holdout-dir", str(work / "no-holdout"),
        "--trade-gate-dir", str(places.trade_gate_dir), "--early-start", registered.early_start.isoformat(),
        "--output-dir", str(work / "deploy"), "--models-dir", str(work / "models"),
        "--data-end", state.training_end, "--trial-count", str(state.trial_count),
        "--stop-at", stop_at.isoformat(), "--parallel-seeds", str(parallel),
    ]


def learned_steps(folder: Path) -> tuple[int, dict[str, int]]:
    """배우던 폴더에 남은 걸음: 예측 묶음의 수와 씨앗마다 마친 바퀴의 수. 바퀴의 기록은 줄만 세고 읽지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    rounds = {}
    for path in sorted((folder / "seeds").glob("*/rounds.jsonl")):
        rounds[path.parent.name] = path.read_bytes().count(b"\n")
    return len(list((folder / "predictions").glob("*.parquet"))), rounds


def free_memory() -> int:
    """지금 쓸 수 있는 메모리(바이트, `/proc/meminfo`의 MemAvailable). 알 수 없으면 0.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    try:
        for line in Path("/proc/meminfo").read_text(encoding="ascii").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def run_night(places: RetrainPlaces, *, holidays: Mapping[int, frozenset[dt.date]], environ: Mapping[str, str],
              now: Callable[[], dt.datetime], sleep: Callable[[float], None] = time.sleep,
              learner: Learner | None = None, memory: Callable[[], int] = free_memory,
              free_bytes: Callable[[Path], int] | None = None) -> NightReport:
    """밤의 살핌 하나(매일 20:55). 바꾸기를 하고, 정한 밤이 아니면 거기서 끝난다(`not_tonight`). 다른 부름이 돌고 있으면
    물러나기를 10분까지 기다리고, 그래도 돌면 `busy`다. 창의 끝까지 `retrain.lock`을 쥐고, 그 안에서 할 계산이 있으면 한다. 할 일이 없거나 탈이 나도 잠금은 창의 끝까지 쥔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    start = learner or start_child
    local = now().astimezone(_KST)
    opens = dt.datetime.combine(local.date(), _OPENS, _KST)
    if not opens - dt.timedelta(minutes=EARLY_MINUTES) <= local < opens:
        opens = local
    night = retrain_night(opens, holidays)
    give_up = now() + _BUSY_WAIT
    while not _is_alone(places) and now() < give_up:
        sleep(_POLL)
    with file_lock(places.root / "run.lock", wait=False) as alone:
        if not alone:
            return NightReport(night, "busy")
        report = NightReport(night, "done" if night is not None else "not_tonight")
        lock = None
        try:
            while (left := (opens - now()).total_seconds()) > 0:  # 몇 분 일찍 불렸다. 쥐고 기다린다.
                if night is not None and lock is None:
                    lock = hold_retrain_lock(places.journal_dir)
                sleep(min(_POLL, left))
            # 바꾸기는 잠금을 기다리지 않고 먼저 한다. 탈이 나도 잠금의 길이는 같다.
            changes = _change(places, holidays, now, report)
            if night is None:
                return report
            while lock is None and (lock := hold_retrain_lock(places.journal_dir)) is None:
                if now() >= night.ends:
                    report.problem = "no_retrain_lock"
                    _tell_error(places, f"no_retrain_lock:{night.day}", "no_retrain_lock", now())
                    return report
                sleep(_POLL)
            report.locked = True
            work = _Night(places, night, environ=environ, now=now, sleep=sleep, memory=memory, free_bytes=free_bytes,
                          learner=start)
            if changes is not None:  # 저녁을 놓쳤으면 배우기 앞에 판정한다. 바꾸는 것은 다음 살핌이다.
                _guarded(places, now, report, lambda: changes.judge(
                    environ=environ, learner=start, sleep=sleep, until=night.ends, memory=memory,
                    least_memory=MEMORY_TO_COMPARE))
            _guarded(places, now, report, work.run)
            report.stage, report.problem = work.stage, report.problem or work.problem
            while (left := (night.ends - now()).total_seconds()) > 0:
                sleep(min(_POLL, left))
            return report
        finally:
            if lock is not None:
                os.close(lock)


def run_evening(places: RetrainPlaces, *, holidays: Mapping[int, frozenset[dt.date]], environ: Mapping[str, str],
                now: Callable[[], dt.datetime], sleep: Callable[[float], None] = time.sleep,
                learner: Learner | None = None, memory: Callable[[], int] = free_memory) -> NightReport:
    """저녁의 살핌(매일 18:10): 함께 굴리기(개장일), 바꾸기, 관문, 지난달의 판정, 밤에 못 한 검사. 18:00~20:55 밖이면 아무것도 하지 않는다
    (`not_now`). 계산은 20:25까지만 하고, 잠들었다 깨어 그때를 넘겼으면 남은 일을 하지 않고
    물러나 밤의 살핌을 막지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    check = check_at(now())
    if check is None or not check.slot.endswith("evening"):
        return NightReport(None, "not_now")
    until = dt.datetime.combine(check.day, _EVENING_ENDS, _KST)
    start = learner or start_child
    with file_lock(places.root / "run.lock", wait=False) as alone:
        if not alone:
            return NightReport(None, "busy")
        report = NightReport(None, "done")
        month = f"{check.day:%Y-%m}"
        last = check.day.replace(day=1) - dt.timedelta(days=1)

        def watcher() -> _Night:
            # 배우는 밤이 아니라 관문을 보고 함께 굴리기와 남은 검사만 한다.
            return _Night(places, RetrainNight(month, NIGHTS + 1, check.day, last, now(), until, True),
                          environ=environ, now=now, sleep=sleep, memory=memory, free_bytes=None, learner=start)

        def roll() -> None:
            rolling = max(dt.datetime.combine(check.day, _ROLLING_ENDS, _KST), now() + _LATE_ROLLING)
            report.problem = watcher().roll(read_month(places, month), min(rolling, until))

        # 오늘 아침에 쓴 모델을 굴려야 하므로 바꾸기보다 먼저다. 탈이 나도 바꾸기와 판정은 그대로 한다.
        _guarded(places, now, report, lambda: end_leftovers(places))
        if is_market_day(check.day, holidays) and now() < until:
            _guarded(places, now, report, roll)
        changes = _change(places, holidays, now, report)
        if changes is not None:
            _guarded(places, now, report, lambda: changes.judge(
                environ=environ, learner=start, sleep=sleep, until=until, memory=memory, least_memory=MEMORY_TO_COMPARE))

        def look() -> None:
            state, work = read_month(places, month), watcher()
            try:
                work.look(state)
            finally:
                report.stage, report.problem = work.stage, report.problem or work.problem

        if now() < until:
            _guarded(places, now, report, look)
        return report


def _is_alone(places: RetrainPlaces) -> bool:
    with file_lock(places.root / "run.lock", wait=False) as alone:
        return alone


def _change(places: RetrainPlaces, holidays: Mapping[int, frozenset[dt.date]], now: Callable[[], dt.datetime],
            report: NightReport) -> Changes | None:
    """남은 자식을 끝내고 바꾸기를 한다. 바꾸는 때(18:00~다음 날 01:00)가 아니거나 탈이 났으면 None이고, 판정도 하지 않는다."""
    _guarded(places, now, report, lambda: end_leftovers(places))
    check = check_at(now())
    if check is None:
        return None
    changes = Changes(places, check, holidays=holidays, now=now)
    return changes if _guarded(places, now, report, changes.run) else None


def _guarded(places: RetrainPlaces, now: Callable[[], dt.datetime], report: NightReport, work: Callable[[], object]) -> bool:
    """work를 부른다. 어떤 탈이든 쓰던 정책은 그대로이고, 까닭을 적고 알리고 나머지를 한다."""
    try:
        work()
        return True
    except Terminated:
        raise
    except Exception as error:  # noqa: BLE001
        report.problem = f"error:{type(error).__name__}"
        _tell_error(places, f"error:{now().astimezone(_KST):%Y-%m-%d}", report.problem, now())
        return False


def _tell_error(places: RetrainPlaces, key: str, code: str, at: dt.datetime) -> None:
    """탈을 알릴 일에 적는다. 그 파일이 깨졌거나 디스크가 꽉 차 적지 못해도 잠금의 길이가 달라지지 않게 지나간다."""
    try:
        tell_once(places, key, code, at)
    except (AgentError, OSError, ValueError):
        print(f"cannot write the notice {code}", file=sys.stderr)


def _read_check(result: ChildResult) -> dict[str, Any] | str | None:
    """검사가 낸 것에서 상태에 적을 값. 틀린 정책이면 까닭의 이름, 검사가 죽었으면 None."""
    if result.killed is not None or result.returncode != 0:
        return None
    try:
        found = json.loads(result.output)
        if found["problem"] is not None:
            return str(found["problem"])
        gap, used, change = (found[name] for name in ("max_weight_gap", "used_weight_gap", "mean_difference"))
        flags = [name for name, is_met in (("wide_seeds", None not in (gap, used) and gap > WIDE_GAP * used),
                                           ("big_change", change is not None and change > BIG_CHANGE)) if is_met]
        return {"fingerprint": found["fingerprint"], "max_weight_gap": gap, "mean_difference": change, "flags": flags}
    except (KeyError, TypeError, ValueError):
        return None


class _Night:
    """retrain.lock을 쥔 밤에 하는 일. 상태는 걸음마다 파일에 남겨, 어디서 끊겨도 다음 부름이 거기서 잇는다."""

    def __init__(self, places: RetrainPlaces, night: RetrainNight, *, environ: Mapping[str, str],
                 now: Callable[[], dt.datetime], sleep: Callable[[float], None], memory: Callable[[], int],
                 free_bytes: Callable[[Path], int] | None, learner: Learner) -> None:
        self.places, self.night, self.now, self.sleep = places, night, now, sleep
        self.memory, self.free_bytes, self.learner = memory, free_bytes, learner
        self.env = child_env(environ)
        self.state: MonthState | None = None
        self.problem: str | None = None

    @property
    def stage(self) -> str | None:
        return None if self.state is None else self.state.stage

    def run(self) -> None:
        tidy_months(self.places, self.night.month, self.now())
        self.state = read_month(self.places, self.night.month)
        if self.state is not None and self.state.ended:
            write_month(self.places, self.state)  # 끝낸 바로 뒤에 끊겼으면 남은 사본을 지운다.
        registered = self._registered()
        if not self._gate_open(registered) or registered is None:
            return
        state = self.state or MonthState(month=self.night.month, training_end=self.night.training_end.isoformat(),
                                         test_id=registered.test_id)
        if state.stage not in ("data", "training", "trained"):
            return
        if state.test_id != registered.test_id:  # 달 가운데 다른 설정이나 1층으로 새로 등록했다(8.3).
            self._end("closed", "registration_changed")
            return
        self._save(state)
        if state.stage == "data" and self.night.number > LAST_DATA_NIGHT:
            self._end("skipped", "data_late")
            return
        if state.stage == "trained":
            self._compute(registered)
            return
        if not self.night.calendar_known:
            self._fail("holidays_unknown")
        elif state.training_end != self.night.training_end.isoformat():
            self._end("skipped", "calendar_changed")
        else:
            self._compute(registered)
        state = self.state
        assert state is not None
        if state.stage == "data" and self.night.number >= LAST_DATA_NIGHT:
            self._end("skipped", self.problem or "data_late")
        elif state.stage == "training" and self.night.number >= NIGHTS:
            self._end("skipped", "not_finished")

    def look(self, state: MonthState | None) -> None:
        """배우지 않는 살핌에서 관문을 보고, 다 배웠는데 검사하지 못한 달이면 검사한다."""
        registered = self._watch(state)
        if registered is not None and state is not None and state.stage == "trained":
            if state.test_id != registered.test_id:
                self._end("closed", "registration_changed")
            else:
                self._compute(registered)

    def roll(self, state: MonthState | None, until: dt.datetime) -> str | None:
        """그날의 함께 굴리기(9.7). 앞에 등록과 관문을 보고, 닫혔으면 굴리지 않는다. 까닭이 달라질 때만 알린다. 빠진 까닭, 다 적었거나
        굴릴 것이 없으면 None."""
        if self._watch(state) is None:
            return None
        code = roll_models(self.places, state, self.night.day, env=self.env, learner=self.learner, now=self.now, sleep=self.sleep,
                           until=until, memory=self.memory, least_memory=MEMORY_TO_COMPARE)
        if code is None:
            return None
        problem = None if code == "ok" else code
        tell_change(self.places, "shadow", problem, self.now())
        return None if problem is None else f"shadow:{problem}"

    # 등록과 관문

    def _watch(self, state: MonthState | None) -> Registered | None:
        """등록과 관문을 본다. 닫혔으면 이번 달의 후보를 닫는다. 등록이 있고 열렸으면 그 등록, 아니면 None."""
        self.state = state
        registered = self._registered()
        if registered is None:
            return None
        if state is not None and not state.ended:
            return registered if self._gate_open(registered) else None
        closed = closed_gate(self.places, registered, self.now())
        tell_change(self.places, "gate", closed, self.now())
        return registered if closed is None else None

    def _registered(self) -> Registered | None:
        from roboframework.backtest import ResearchSettings
        from roboframework.storage.files import StorageError

        try:
            found = read_registered(self.places, self.night.day)
            if found is not None:
                settings = ResearchSettings.from_json(self.places.settings_file.read_text(encoding="utf-8"))
                if settings.id != found.settings_id:
                    self.problem = "settings_changed"
        except (StorageError, OSError, ValueError, TypeError, KeyError):
            self.problem = "registration_broken"
        tell_change(self.places, "registration", self.problem, self.now())
        if self.problem is not None:
            return None
        if found is None:
            self.problem = "not_registered"
        return found

    def _gate_open(self, registered: Registered | None) -> bool:
        """관문을 다시 본다. 닫혔으면 까닭이 바뀔 때만 알리고 그달의 후보를 닫는다. 쓰던 정책은 건드리지 않는다."""
        closed = closed_gate(self.places, registered, self.now())
        tell_change(self.places, "gate", closed, self.now())
        if closed is None:
            return True
        self.problem = closed
        if self.state is None:
            self.state = MonthState(month=self.night.month, training_end=self.night.training_end.isoformat())
        if not self.state.ended:
            self._end("closed", closed, tell=False)
        return False

    # 상태

    def _save(self, state: MonthState) -> None:
        write_month(self.places, state)
        self.state = state

    def _end(self, stage: str, reason: str, *, tell: bool = True) -> None:
        assert self.state is not None
        self.state = end_month(self.places, self.state, stage, reason, self.now(), tell=tell)

    def _fail(self, code: str) -> None:
        """이 밤에 배우지 못한 까닭을 남긴다. 다음 정한 밤에 다시 본다."""
        assert self.state is not None
        self.problem = code
        self._save(replace(self.state, problems={**self.state.problems, self.night.day.isoformat(): code}))

    # 계산 잠금(6.3)

    def _compute(self, registered: Registered) -> None:
        while True:
            lock = hold_compute(self.places, self.night.ends, self.now, self.sleep)
            if isinstance(lock, str):
                self._fail(lock)
                if lock != "no_compute_lock":
                    tell_once(self.places, f"{lock}:{self.night.day}", lock, self.now())
                return
            try:
                again = self._work(registered, lock)
            finally:
                os.close(lock)
            if not again:
                return

    def _homework_waits(self) -> bool:
        return homework_waits(self.places, self.now)

    def _pause(self) -> None:
        self.sleep(max(1.0, min(_POLL, (self.night.ends - self.now()).total_seconds())))

    # 자료와 배우기. 참이면 숙제에 비켜 준 것이라 계산 잠금을 다시 기다린다.

    def _work(self, registered: Registered, lock: int) -> bool:
        assert self.state is not None
        if self.state.stage == "trained":
            return self._check(registered, lock)
        looked: dt.datetime | None = None
        problem: str | None = None
        while self.state.stage == "data":
            if not evening_done(self.places.data_dir, self.night.day, self.now()):
                problem = "evening_unfinished"
            elif looked is None or self.now() - looked >= _DATA_POLL:
                looked = self.now()
                problem = self._copy(registered)
                if self.state.stage != "data":
                    break
            if problem not in LATE_DATA or self.now() >= self.night.ends:
                self._fail(str(problem))
                return False
            if self._homework_waits():
                return True
            self._pause()
        if self.state.ended:
            return False
        work = self.places.work(self.state.month)
        assert self.state.files is not None
        if not copy_is_intact(work / "data", self.state.files):
            self._end("skipped", "copy_changed")
            return False
        if self._is_expected(registered):  # 다 배우고 적기 앞에 끊겼다. 다시 부르지 않는다.
            self._save(replace(self.state, stage="trained", running=None))
            return self._check(registered, lock)
        if self.state.running is not None and not self._count_death():  # 앞의 부름이 배우는 중에 끊겼다.
            return False
        if not self._gate_open(registered):
            return False
        # 숙제의 기다림은 부르기 바로 앞에 본다.
        if self._homework_waits():
            return True
        rounds = learned_steps(work / "deploy")[1]
        done = len(rounds) == len(registered.seeds) and min(rounds.values()) >= registered.rounds
        needed = OPENING_SECONDS + STEP_SECONDS["divergence" if done else "round"]
        if self.now() + dt.timedelta(seconds=needed) > self.night.ends:
            self._fail("no_time")
            return False
        free = self.memory()
        if free < MEMORY_TO_LEARN:
            self._fail("low_memory")
            return False
        parallel = min(self.state.parallel, len(registered.seeds), 3 if free >= MEMORY_FOR_ALL else 2)
        return self._call(registered, lock, parallel)

    def _copy(self, registered: Registered) -> str | None:
        """자료를 보고 사본을 뜬다. 뜨지 못한 까닭, 떴거나 그달을 끝냈으면 None."""
        from roboframework.experiments.journal import ExperimentJournal

        assert self.state is not None
        last = self.night.training_end
        problem = data_problem(self.places.data_dir, last, registered.early_start)
        if problem is not None:
            return problem
        journal = ExperimentJournal(self.places.journal_dir)
        datasets = external_datasets(journal.read(registered.attempt).experiment)
        target = self.places.work(self.state.month) / "data"
        try:
            files = copy_data(self.places.data_dir, target, datasets, free_bytes=self.free_bytes)
        except CopyProblem as found:
            if found.code != "disk":
                return found.code
            self._end("skipped", "disk")
            return None
        # 뜨는 사이에 원본이 바뀌었을 수 있으므로 사본 자체를 한 번 더 본다.
        problem = data_problem(target, last, registered.early_start)
        if problem is not None:
            return problem
        self._save(replace(self.state, stage="training", files=files, trial_count=journal.count()))
        return None

    def _call(self, registered: Registered, lock: int, parallel: int) -> bool:
        assert self.state is not None
        argv = deploy_command(self.places, self.state, registered, stop_at=self.night.ends, parallel=parallel)
        result = self._start(argv, lock, self.night.ends + dt.timedelta(seconds=OVERRUN_SECONDS))
        if result is None:
            return False
        again = self._settle(registered, result)
        return self._check(registered, lock) if self.state.stage == "trained" else again

    def _check(self, registered: Registered, lock: int) -> bool:
        """다 배운 정책의 검사(4절). 지나면 `checked`, 틀리면 그달을 닫는다. 새 정책은 남겨 사람이 본다."""
        assert self.state is not None and self.state.files is not None
        work = self.places.work(self.state.month)
        if not copy_is_intact(work / "data", self.state.files) or not self._is_expected(registered):
            self._end("closed", "check:changed")
            return False
        if self.state.running is not None and not self._count_death():  # 앞의 부름이 검사하는 중에 끊겼다.
            return False
        if not self._gate_open(registered):
            return False
        if self._homework_waits():
            return True
        if self.now() + dt.timedelta(seconds=CHECK_SECONDS) > self.night.ends:
            self._fail("no_time")
            return False
        if self.memory() < MEMORY_TO_LEARN:
            self._fail("low_memory")
            return False
        argv = [
            sys.executable, "-m", "roboframework.agents.retrain_check", "roll", str(work / "deploy"),
            "--used", str(registered.folder), "--data-dir", str(work / "data"), "--journal-dir", str(self.places.journal_dir),
            "--settings", str(self.places.settings_file), "--end", self.state.training_end,
            "--trial-count", str(self.state.trial_count), "--models-dir", str(work / "check-models"),
        ]
        result = self._start(argv, lock, self.night.ends)
        if result is None:
            return False
        if result.killed == "stopped":
            self._save(replace(self.state, running=None))
            return True
        found = _read_check(result)
        if found is None:
            if self._count_death():
                self._fail(f"check:{result.killed or result.returncode}")
        elif isinstance(found, str):
            self._end("closed", f"check:{found}")
        else:
            # 검사한 날의 다음 거래일부터 함께 굴린다.
            self._save(replace(self.state, stage="checked", running=None, check={**found, "on": self.night.day.isoformat()}))
            drop_copy(self.places, self.state.month)
        return False

    def _start(self, argv: Sequence[str], lock: int, deadline: dt.datetime) -> ChildResult | None:
        """도는 중이라고 적고 자식을 띄운다. 앞의 자식이 아직 살아 있으면 None."""
        assert self.state is not None

        def starting() -> None:
            assert self.state is not None
            self._save(replace(self.state, running=self.now().isoformat()))

        try:
            result = call_child(self.places, self.state.month, self.learner, argv, self.env, lock, deadline, self.now,
                                starting=starting)
        except BaseException:  # 이 프로세스가 살아서 자식을 끝냈다(멈추라는 신호, 띄우지 못함). 죽음으로 세지 않는다.
            self._save(replace(self.state, running=None))
            raise
        if result is None:
            self._fail("child_running")
        return result

    def _settle(self, registered: Registered, result: ChildResult) -> bool:
        assert self.state is not None
        if result.killed in ("stopped", "overrun") or (result.killed is None and result.returncode == EXIT_PAUSED):
            self._save(replace(self.state, running=None))
            if result.killed == "stopped":
                return True
            self.problem = result.killed or "paused"
            return False
        if result.killed is None and result.returncode == 0:
            if not self._is_expected(registered):
                self._end("skipped", "wrong_policy")
            else:
                self._save(replace(self.state, stage="trained", running=None))
            return False
        if result.killed is None and result.returncode == EXIT_REFUSED:
            if self._gate_open(registered):  # 닫혔으면(부르는 사이에) 관문의 까닭으로 이미 끝났다.
                self._end("closed", "refused")
            return False
        if result.killed == "memory":
            self._save(replace(self.state, parallel=2))
        if self._count_death():
            self._fail("memory" if result.killed == "memory" else f"exit:{result.returncode}")
        return False

    def _count_death(self) -> bool:
        """배우다가 끊긴 것을 한 번 센다. 걸음이 나아갔으면 새로 센다. 같은 걸음에서 DEATHS번이면 건너뛰고 거짓."""
        assert self.state is not None
        predicted, rounds = learned_steps(self.places.work(self.state.month) / "deploy")
        here = "check" if self.state.stage == "trained" else json.dumps([predicted, rounds], sort_keys=True)
        died = self.state.died + 1 if self.state.stuck_at == here else 1
        self._save(replace(self.state, running=None, died=died, stuck_at=here))
        if died >= DEATHS:
            self._end("skipped", "died")
            return False
        return True

    def _is_expected(self, registered: Registered) -> bool:
        assert self.state is not None
        try:
            made: Any = read_json(self.places.work(self.state.month) / "deploy" / "deploy.json", _DEPLOY_MAX_BYTES)
            return (made["based_on"]["test_id"], made["setting_id"], tuple(made["seeds"]), made["rounds"],
                    made["training"]["end"]) == (registered.test_id, registered.setting_id, registered.seeds,
                                                 registered.rounds, self.state.training_end)
        except (AgentFileError, KeyError, TypeError):
            return False


def main(argv: Sequence[str] | None = None, *, environ: Mapping[str, str] | None = None) -> int:
    """명령줄: `night`(20:55), `evening`(18:10), `register <폴더>`와 `rollback`(사람). 켜지 않았으면
    (`ROBOFRAMEWORK_RETRAIN_DIR` 없음) `off`를 찍고 0, 자리가 틀리거나 거절이면 2, 멈추라는 신호면 143.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.agents.retrain")
    commands = parser.add_subparsers(dest="task", required=True)
    for name in ("night", "evening", "rollback"):
        commands.add_parser(name)
    registering = commands.add_parser("register")
    registering.add_argument("folder", type=Path)
    registering.add_argument("--holdout-warm-start", action="store_true", help="warm up the paper policy with holdout history")
    registering.add_argument("--confirm", help="the first 16 letters of the fingerprint that the first call shows")
    options = parser.parse_args(argv)
    env = dict(os.environ if environ is None else environ)
    from roboframework.agents.compute import read_holidays

    try:
        places = RetrainPlaces.from_env(env)
        if places is None:
            print(json.dumps({"result": "off"}))
            return 0
        holidays = {} if places.holidays_file is None else read_holidays(places.holidays_file)
        signal.signal(signal.SIGTERM, _terminate)
        places.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        moment = dt.datetime.now(dt.UTC)
        if options.task == "rollback":
            print(json.dumps({"result": "asked", "policy": ask_rollback(places, f"command-{moment:%Y%m%dT%H%M%S}")}))
            return 0
        if options.task == "register":
            with file_lock(places.root / "run.lock", wait=False) as alone:
                if not alone:
                    raise AgentRefused("the retraining is running; try again later")
                found = register(places, options.folder.resolve(), holidays=holidays, now=moment, confirm=options.confirm,
                                 load=lambda folder: _load_problem(folder, env), holdout_warm_start=options.holdout_warm_start)
            print(json.dumps(found, ensure_ascii=False))
            return 0
        run = run_night if options.task == "night" else run_evening
        report = run(places, holidays=holidays, environ=env, now=lambda: dt.datetime.now(dt.UTC))
    except Terminated:
        print("terminated", file=sys.stderr)
        return 143
    except (AgentRefused, AgentError, OSError, ValueError, RuntimeError) as error:
        print(f"refused: {type(error).__name__}: {error}", file=sys.stderr)
        return 2
    print(json.dumps({"result": report.result, "locked": report.locked, "stage": report.stage,
                      "problem": report.problem}))
    return 0


def _load_problem(folder: Path, environ: Mapping[str, str]) -> str | None:
    """정책을 새 프로세스에서 읽어 본다(4절의 1)."""
    done = subprocess.run([sys.executable, "-m", "roboframework.agents.retrain_check", "load", str(folder)],
                          env=child_env(environ), capture_output=True, text=True, timeout=300)
    return "crashed" if done.returncode != 0 else json.loads(done.stdout)["problem"]


def _terminate(signum: int, frame: object) -> None:
    raise Terminated(f"signal {signum}")


if __name__ == "__main__":
    raise SystemExit(main())
