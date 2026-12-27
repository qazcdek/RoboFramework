"""에이전트 예약: 에이전트를 정한 때 돌리는 사용자 권한의 systemd timer와, 그 단위가 부르는 명령.

설치하지 않고 무엇을 할지 보이는 `install --dry-run`이 있다. 단위 파일은 이 도구의 이름(`roboframework-agent-*`)만
쓰고 지운다. 부르는 명령은 숙제와 함께 쓰는 계산 잠금을 쥐지도 만들지도 않는다(제안 실행기 혼자 쥔다, 18.3).

@doc: knowledge/semantic/design/Deploy.md#18-에이전트-예약
"""

import datetime as dt
import json
import logging
import os
import shlex
import signal
import stat
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FrameType
from typing import Any

from roboframework.services.docker_cleanup import (
    CommandMissingError,
    CommandResult,
    Runner,
    run_command,
)
from roboframework.services.homework import compute_lock_text

_LOG = logging.getLogger(__name__)
_KST = dt.timezone(dt.timedelta(hours=9))

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_ENV = 2

# 단위 이름의 앞부분. 이 도구는 이 이름의 단위만 쓰고 지운다.
# @doc: knowledge/semantic/design/Deploy.md#181-예약표
UNIT_PREFIX = "roboframework-agent-"
# 정한 때에서 이만큼 넘게 늦은 부르기는 하지 않는다(놓친 회차를 몰아 돌지 않음).
# @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
GRACE = dt.timedelta(minutes=20)
# 매일 어떤 에이전트도 시작하지 않는 때(아침의 목표와 매매 준비).
# @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
MORNING_BLOCK = (dt.time(7, 0), dt.time(9, 10))
# 개장일에 시작하지 않는 때(장중).
# @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
MARKET_BLOCK = (dt.time(9, 10), dt.time(15, 30))
# 서비스들을 멈추는 시각.
# @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
QUIET_AT = dt.time(7, 0)
QUIET_NAME = "quiet"
QUIET_LINE = "stopped the agents for the morning"
# 멈추라는 신호를 받은 뒤 자식을 기다리는 때(초). 단위의 TimeoutStopSec(60초)보다 짧아야 한다. 길면 systemd가 사람이
# 멈춘 것을 시간 한도로 적는다.
# @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
STOP_WAIT = 50.0
ACTIONS = ("install", "status", "stop", "uninstall", "run", "quiet", "ended", "check")

_AGENTS_DIR = "ROBOFRAMEWORK_AGENTS_DIR"
_AGENTS_KEY = "ROBOFRAMEWORK_AGENTS_SECRETS_KEY_FILE"
_AGENTS_STORE = "ROBOFRAMEWORK_AGENTS_SECRETS_FILE"
_MAIN_KEY = "ROBOFRAMEWORK_SECRETS_KEY_FILE"
_MAIN_STORE = "ROBOFRAMEWORK_SECRETS_FILE"
_JOURNAL = "ROBOFRAMEWORK_JOURNAL_DIR"
_CONFIRMATION_NAMES = "ROBOFRAMEWORK_CONFIRMATION_NAMES_DIR"
_HOLIDAYS = "ROBOFRAMEWORK_MARKET_HOLIDAYS"
_HOMEWORK_DIR = "ROBOFRAMEWORK_HOMEWORK_DIR"
# 꼭 있어야 하는 변수(18.4).
_REQUIRED = (
    _AGENTS_DIR,
    _AGENTS_KEY,
    _AGENTS_STORE,
    "ROBOFRAMEWORK_DATA_DIR",
    _JOURNAL,
    "ROBOFRAMEWORK_SCREENING_DIR",
    "ROBOFRAMEWORK_RESEARCH_SETTINGS",
)
# 요일의 systemd 이름과 한국어(월요일부터).
_WEEKDAYS = (("Mon", "월"), ("Tue", "화"), ("Wed", "수"), ("Thu", "목"), ("Fri", "금"), ("Sat", "토"), ("Sun", "일"))
# 경로가 아닌 기본 변수(절대 경로 검사를 하지 않음).
_NOT_PATHS = frozenset({"PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "ROBOFRAMEWORK_RETRAIN_SWAP"})


@dataclass(frozen=True)
class AgentJob:
    """예약 하나: 이름, 부르는 모듈, 정한 때(한국 시각), 한 번의 한도(초), 에이전트 설계의 실행기 이름.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """

    name: str
    module: str
    times: tuple[dt.time, ...]
    max_seconds: int
    agent: str
    # 때마다 그날의 종류로 거르기: (시각, "market"|"holiday"). 적지 않은 때는 날을 가리지 않는다.
    days: tuple[tuple[dt.time, str], ...] = ()
    # 한 주에 한 번만 도는 예약의 요일(월요일 0). 없으면 날마다다.
    weekday: int | None = None
    # 모듈 뒤에 붙이는 인자.
    args: tuple[str, ...] = ()
    # 정한 때에서 이만큼까지 늦은 부르기만 한다.
    grace: dt.timedelta = GRACE

    def runs_on(self, slot: dt.datetime, holidays: Mapping[int, frozenset[dt.date]]) -> bool:
        """그 때(slot, 한국 시각)에 그날 돌아야 하는가. 휴장일을 모르는 평일은 개장일이다.

        @doc: knowledge/semantic/design/Deploy.md#181-예약표
        """
        from roboframework.agents.compute import is_market_day

        local = slot.astimezone(_KST)
        for moment, kind in self.days:
            if moment == local.timetz().replace(tzinfo=None):
                market = is_market_day(local.date(), holidays) is not False
                return market if kind == "market" else not market
        return True

    @property
    def service(self) -> str:
        return f"{UNIT_PREFIX}{self.name}.service"

    @property
    def timer(self) -> str:
        return f"{UNIT_PREFIX}{self.name}.timer"

    def on_calendar(self) -> tuple[str, ...]:
        """타이머의 `OnCalendar` 값들(한국 시각의 시간대를 붙임).

        @doc: knowledge/semantic/design/Deploy.md#181-예약표
        """
        day = "" if self.weekday is None else f"{_WEEKDAYS[self.weekday][0]} "
        return tuple(f"{day}*-*-* {moment:%H:%M}:00 Asia/Seoul" for moment in self.times)


def _hours(*hours: int, minute: int) -> tuple[dt.time, ...]:
    return tuple(dt.time(hour, minute) for hour in hours)


# 예약표(18.1).
# @doc: knowledge/semantic/design/Deploy.md#181-예약표
JOBS: tuple[AgentJob, ...] = (
    AgentJob("collect", "roboframework.agents.collect_run", _hours(17, 19, minute=10), 3600, "collect"),
    AgentJob("convert", "roboframework.agents.convert", _hours(19, minute=40), 3600, "convert"),
    AgentJob(
        "model",
        "roboframework.agents.model_round",
        (dt.time(9, 30), dt.time(20, 30)),
        3600,
        "model",
        days=((dt.time(9, 30), "holiday"), (dt.time(20, 30), "market")),
    ),
    AgentJob(
        "execute",
        "roboframework.agents.execute",
        _hours(0, *range(10, 24), minute=5),
        12 * 3600 + 1800,
        "execute",
    ),
    # 두 수집(17:10, 19:10) 사이. 한도 40분이면 늦어도 19:07에 끝난다. 재학습 설계의 18:10에는 15분을 비워 둔다.
    AgentJob("trade", "roboframework.agents.trade_round", (dt.time(18, 25),), 2400, "trade", weekday=0),
)
# 뒤에 더한 예약. 단위 파일이 없으면(더하기 앞에 설치했거나 설치하지 않은 컴퓨터) systemctl에 그 이름을 주지 않는다.
# 없는 단위의 이름이 하나라도 있으면 systemctl이 실패로 끝난다.
_ADDED_LATER = frozenset({"trade", "retrain", "retrain-evening"})
# 다시 학습의 폴더를 주는 변수. 없으면 단위를 만들지 않는다.
_RETRAIN_DIR = "ROBOFRAMEWORK_RETRAIN_DIR"
_RETRAIN_SWAP = "ROBOFRAMEWORK_RETRAIN_SWAP"
# 다시 학습의 밤의 살핌(18.9). 에이전트가 아니므로 JOBS에 넣지 않는다(봇이 실패를 세는 이름, 에이전트의 환경, 확인 장부의
# 겹침 검사가 JOBS를 본다). 한도는 20:55부터 02:00까지로, 코드가 스스로 자식을 끊는 01:30보다 길고 07:00보다 짧다.
# @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
RETRAIN_JOB = AgentJob("retrain", "roboframework.agents.retrain", (dt.time(20, 55),), 5 * 3600 + 300, "retrain",
                       args=("night",))
# 저녁의 살핌. 밤의 부름과 같은 잠금을 쥐므로 20:55 앞에 꼭 끝나야 한다: 늦어도 18:15에 시작해 한도(2시간 35분)로 20:50,
# 끝내는 여유 1분까지 20:51이다. 정한 때에 시작하면 한도는 코드가 계산을 그치는 20:25보다 뒤다.
# @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
RETRAIN_EVENING = AgentJob("retrain-evening", "roboframework.agents.retrain", (dt.time(18, 10),), 2 * 3600 + 35 * 60,
                           "retrain", args=("evening",), grace=dt.timedelta(minutes=5))
RETRAIN_JOBS = (RETRAIN_EVENING, RETRAIN_JOB)
# 다시 학습의 단위에 넣는 변수(BASE_ENV 밖). 검사와 LLM의 폴더는 다시 학습 폴더가 그것과 겹치는지 보는 데만 쓴다.
_RETRAIN_ENV = (
    _RETRAIN_DIR,
    _RETRAIN_SWAP,
    _AGENTS_DIR,
    "ROBOFRAMEWORK_DATA_DIR",
    _JOURNAL,
    "ROBOFRAMEWORK_ALLOCATION_DIR",
    "ROBOFRAMEWORK_RESEARCH_SETTINGS",
    _HOLIDAYS,
    "ROBOFRAMEWORK_TRADE_GATE_DIR",
    "ROBOFRAMEWORK_TRADING_DIR",
    "ROBOFRAMEWORK_CONFIRMATION_DIR",
    "ROBOFRAMEWORK_HOLDOUT_DIR",
    "ROBOFRAMEWORK_SCREENING_DIR",
    "ROBOFRAMEWORK_LLM_DIR",
    # 실전이 있을 때만 있다. 판정의 상대인 실전의 모델을 읽는 데만 쓴다(EngineRetrain.md 9.8).
    "ROBOFRAMEWORK_LIVE_LEDGER_DIR",
    "ROBOFRAMEWORK_LIVE_POLICY_POINTER",
)
_ALL_JOBS = (*JOBS, *RETRAIN_JOBS)


def job_named(name: str) -> AgentJob:
    """이름의 예약. 없으면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """
    for job in _ALL_JOBS:
        if job.name == name:
            return job
    raise ValueError(f"unknown agent job {name!r}; one of {[job.name for job in _ALL_JOBS]}")


def fire_times(job: AgentJob, day: dt.date) -> list[dt.datetime]:
    """그 날(한국 날짜)에 그 예약이 도는 때(한국 시각), 이른 것부터.

    @doc: knowledge/semantic/design/Deploy.md#181-예약표
    """
    if job.weekday is not None and day.weekday() != job.weekday:
        return []
    return sorted(dt.datetime.combine(day, moment, _KST) for moment in job.times)


def next_fires(job: AgentJob, after: dt.datetime, count: int = 3) -> list[dt.datetime]:
    """after보다 뒤의 때 count개(한국 시각).

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    local = after.astimezone(_KST)
    found: list[dt.datetime] = []
    day = local.date()
    while len(found) < count:
        found += [moment for moment in fire_times(job, day) if moment > local]
        day += dt.timedelta(days=1)
    return found[:count]


def due_slot(job: AgentJob, now: dt.datetime) -> dt.datetime | None:
    """now가 정한 때부터 그 예약의 grace(보통 GRACE) 안이면 그 때, 아니면 None(늦은 부르기).

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    local = now.astimezone(_KST)
    for day in (local.date() - dt.timedelta(days=1), local.date()):
        for moment in fire_times(job, day):
            if moment <= local < moment + job.grace:
                return moment
    return None


def blocked_reason(now: dt.datetime, holidays: Mapping[int, frozenset[dt.date]]) -> str | None:
    """어떤 에이전트도 시작하지 않는 때면 그 까닭(`morning`, `market`), 아니면 None. 휴장일을 모르는 평일은 개장일.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    from roboframework.agents.compute import is_market_day

    local = now.astimezone(_KST)
    clock = local.timetz().replace(tzinfo=None)
    if MORNING_BLOCK[0] <= clock < MORNING_BLOCK[1]:
        return "morning"
    if MARKET_BLOCK[0] <= clock < MARKET_BLOCK[1] and is_market_day(local.date(), holidays) is not False:
        return "market"
    return None


def allowed_names(job: AgentJob) -> tuple[str, ...]:
    """그 예약의 단위 파일에 넣어도 되는 변수 이름(에이전트 설계 2절의 허락 목록).

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.env import AGENT_ENV, BASE_ENV

    if job in RETRAIN_JOBS:
        return (*BASE_ENV, *_RETRAIN_ENV)
    names = [*BASE_ENV, *AGENT_ENV[job.agent]]
    if job.agent in ("collect", "convert", "model", "trade"):
        names += [_AGENTS_KEY, _AGENTS_STORE]
    if job.agent == "model":
        names += [_JOURNAL, _CONFIRMATION_NAMES]
    if job.agent == "trade":
        # 매매 관문과 확인 장부의 폴더는 주지 않는다. 휴장일 파일도 필요 없다(18:25는 어느 날에도 막는 때가 아니다).
        names.append(_JOURNAL)
    if job.agent in ("execute", "model"):
        names.append(_HOLIDAYS)
    return tuple(dict.fromkeys(names))


def check_environment(environ: Mapping[str, str]) -> None:
    """설치에 꼭 있어야 하는 변수와 경로, 에이전트 폴더, 에이전트 키 보관소, 숙제 폴더의 자리를 본다.
    틀리면 변수 이름을 담은 ValueError(키의 값은 풀지 않음).

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.env import child_environment
    from roboframework.agents.errors import AgentRefused
    from roboframework.agents.paths import agents_root

    for name in _REQUIRED:
        value = environ.get(name, "").strip()
        if not value:
            raise ValueError(f"{name} is not set")
        if not Path(value).is_absolute():
            raise ValueError(f"{name} must be an absolute path")
    try:
        agents_root(environ)
        child_environment("collect", _without_forbidden(environ))
    except AgentRefused as error:
        raise ValueError(str(error)) from None
    homework = environ.get(_HOMEWORK_DIR, "").strip()
    expected = Path(environ[_JOURNAL].strip()).parent / "homework"
    if homework and Path(homework).expanduser() != expected:
        raise ValueError(
            f"{_HOMEWORK_DIR} must be {expected} so the proposal executor shares its compute.lock"
        )


def retrain_wanted(environ: Mapping[str, str]) -> bool:
    """다시 학습의 두 살핌을 설치하라는 환경인가(폴더의 변수가 있음). 자리나 값이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#189-다시-학습의-밤
    """
    if not environ.get(_RETRAIN_DIR, "").strip():
        return False
    from roboframework.agents.errors import AgentRefused
    from roboframework.agents.retrain_state import RetrainPlaces

    try:
        RetrainPlaces.from_env(unit_environment(RETRAIN_JOB, environ))
    except AgentRefused as error:
        raise ValueError(str(error)) from None
    return True


def prepare_confirmation_ledger(environ: Mapping[str, str], *, dry_run: bool = False) -> list[str]:
    """1층 확인 장부의 폴더가 없으면 권한 700의 빈 폴더로 만든다(안에 파일을 두지 않음). 이미 있으면 내용과 권한을
    바꾸지 않고, 주인 밖에게 열려 있거나 읽지 못하면 경고 줄을 낸다. 알릴 줄들을 돌려준다. 변수가 없으면 아무것도 하지
    않고 빈 목록이다. dry_run이면 만들지 않는다. 폴더가 아님, 회차가 받는 폴더와 겹침, 위 폴더가 없음은 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    value = environ.get(_CONFIRMATION_NAMES, "").strip()
    if not value:
        return []
    folder = Path(value)
    if not folder.is_absolute():
        raise ValueError(f"{_CONFIRMATION_NAMES} must be an absolute path")
    _refuse_shared_place(folder, environ)
    try:
        info = folder.stat()
    except PermissionError as error:
        # 위 폴더에 들어갈 수 없어 있는지도 모른다. 만들지 않는다.
        return [_unreadable_ledger(folder, error)]
    except OSError:
        info = None
    if info is not None and stat.S_ISDIR(info.st_mode):
        mode = stat.S_IMODE(info.st_mode)
        lines = [f"confirmation ledger folder {folder}: already there, left as it is"]
        try:
            os.listdir(folder)  # 회차가 읽는 방법과 같다
        except OSError as error:
            lines.append(_unreadable_ledger(folder, error))
        if mode & 0o077:
            lines.append(
                f"warning: {folder} is open to other users (mode {mode:o}), so they could see which candidates were"
                f" confirmed; its mode was not changed, run: chmod 700 {shlex.quote(str(folder))}"
            )
        return lines
    if os.path.lexists(folder):
        raise ValueError(f"{_CONFIRMATION_NAMES} is not a folder")
    if not folder.parent.is_dir():
        raise ValueError(f"the parent folder of {_CONFIRMATION_NAMES} does not exist; check the path or make it first")
    if dry_run:
        return [f"confirmation ledger folder {folder}: would be made, empty, mode 700"]
    folder.mkdir(mode=0o700)
    return [
        f"confirmation ledger folder {folder}: made, empty, mode 700;"
        " if layer 1 candidates were already confirmed, this is the wrong folder"
    ]


def prepare_control(environ: Mapping[str, str], *, dry_run: bool = False) -> list[str]:
    """아직 쓴 적이 없는 에이전트 폴더에 `control/`과 그 밖의 하위 폴더를 권한 700으로 만든다. 알릴 줄들을 돌려준다.

    있으면 그대로 두고, 이 사용자의 것이 아니거나 남에게 열려 있으면 경고한다. 쓰던 폴더에 없으면 `STOP`이 함께 사라졌을
    수 있으므로 만들지 않고 경고한다. dry_run이면 만들지 않는다. 링크이거나 폴더가 아니면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.errors import AgentRefused
    from roboframework.agents.paths import AgentPaths, agents_root, check_folders, prepare_folders

    try:
        paths = AgentPaths(agents_root(environ))
        check_folders(paths)
        folder = paths.control_dir
        if not os.path.lexists(folder):
            if paths.used():
                return [
                    f"warning: {folder} is missing from an agents folder already in use, so every agent counts as"
                    " stopped and the bot cannot start with the agents desk; run python -m roboframework.agents stop"
                    " or resume to make it"
                ]
            if not dry_run:
                prepare_folders(paths)
            return [f"agents control folder {folder}: {'would be made' if dry_run else 'made'}, mode 700"]
    except AgentRefused as error:
        raise ValueError(str(error)) from None
    info = folder.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"{folder} is not a folder")
    if info.st_uid != os.getuid():
        return [
            f"warning: {folder} belongs to user {info.st_uid}, not to this user, so STOP may not be writable;"
            f" run: sudo chown -R \"$(id -u):$(id -g)\" {shlex.quote(str(folder))}"
        ]
    mode = stat.S_IMODE(info.st_mode)
    if mode != 0o700:
        return [f"warning: {folder} has mode {mode:o}, not 700; run: chmod 700 {shlex.quote(str(folder))}"]
    return []


def layer1_notice(environ: Mapping[str, str]) -> str | None:
    """모델 에이전트를 켰거나 켤 준비(확인 장부의 폴더)를 했는데 아침 목표의 1층 번호가 없거나 틀리면 알릴 줄. 괜찮으면
    None이다. 번호의 값은 에이전트에 넘기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.errors import AgentRefused
    from roboframework.agents.settings import load_settings
    from roboframework.services.targets import ATTEMPT_ENV, layer1_attempt

    folder = environ.get(_AGENTS_DIR, "").strip()
    try:
        enabled = bool(folder) and load_settings(Path(folder) / "agents.toml").model_agent
    except AgentRefused:
        enabled = False  # 틀린 설정이면 회차가 스스로 거절한다.
    if enabled:
        state = "the model agent is on"
    elif environ.get(_CONFIRMATION_NAMES, "").strip():
        state = "the model agent is being prepared"
    else:
        return None
    try:
        if layer1_attempt(environ) is not None:
            return None
        problem = f"{ATTEMPT_ENV} is not set"
    except ValueError as error:
        problem = str(error)
    return (
        f"warning: {state} but {problem}, so any experiment that tops the ranking would run the paper account"
        " from the next morning; set it for the targets service first"
    )


def _refuse_shared_place(folder: Path, environ: Mapping[str, str]) -> None:
    """장부의 자리가 어떤 회차든 받는 폴더와 같거나 겹치면 ValueError. 안에 두면 무엇을 확인했는지 드러나고, 담으면
    장부가 모르는 폴더라고 거절한다."""
    real = Path(os.path.realpath(folder))
    names = dict.fromkeys(name for job in JOBS for name in allowed_names(job) if name.endswith("_DIR"))
    for name in names:
        value = environ.get(name, "").strip()
        if not value or name == _CONFIRMATION_NAMES:
            continue
        other = Path(os.path.realpath(value))
        if real.is_relative_to(other) or other.is_relative_to(real):
            raise ValueError(f"{_CONFIRMATION_NAMES} must not overlap {name}, a folder the agent rounds are given")


def _unreadable_ledger(folder: Path, error: OSError) -> str:
    return (
        f"warning: {folder} cannot be read by this user ({type(error).__name__}), so the model round will skip with"
        " confirmation_names_unreadable; fix its owner or mode, nothing was changed"
    )


def unit_environment(job: AgentJob, environ: Mapping[str, str]) -> dict[str, str]:
    """단위 파일에 넣을 변수: 허락한 이름 가운데 값이 있는 것. 값이 단위 파일에 쓸 수 없으면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    chosen: dict[str, str] = {}
    for name in allowed_names(job):
        value = environ.get(name, "")
        if not value.strip():
            continue
        if any(char in value for char in '"\\\n\r') or any(ord(char) < 32 for char in value):
            raise ValueError(f"{name} has a character a unit file cannot hold")
        if name not in _NOT_PATHS and not Path(value).is_absolute():
            raise ValueError(f"{name} must be an absolute path")
        chosen[name] = value
    return chosen


def job_environment(job: AgentJob, environ: Mapping[str, str]) -> dict[str, str]:
    """부를 때 에이전트에게 줄 새 환경: 허락한 이름만 고른다. 수집과 변환은 에이전트 키 보관소를 검사한 뒤
    `ROBOFRAMEWORK_SECRETS_*`로 바꿔 넘긴다(그 둘은 LLM을 자기 프로세스에서 염). 틀리면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#184-환경과-키-보관소
    """
    from roboframework.agents.env import FORBIDDEN_ENV, child_environment
    from roboframework.agents.errors import AgentRefused

    allowed = allowed_names(job)
    seen = [name for name in FORBIDDEN_ENV if name not in allowed and environ.get(name, "").strip()]
    if seen:
        _LOG.warning("not passing forbidden variables to the agent: %s", ", ".join(seen))
    child = {name: environ[name] for name in allowed if environ.get(name, "")}
    if job.agent in ("collect", "convert"):
        # 에이전트 코드의 child_environment가 보관소를 검사하고 원래 이름으로 바꾼다(실행기와 같은 방식).
        try:
            mapped = child_environment(job.agent, _without_forbidden(environ))
        except AgentRefused as error:
            raise ValueError(str(error)) from None
        child.pop(_AGENTS_KEY, None)
        child.pop(_AGENTS_STORE, None)
        child[_MAIN_KEY] = mapped[_MAIN_KEY]
        child[_MAIN_STORE] = mapped[_MAIN_STORE]
    return child


def _without_forbidden(environ: Mapping[str, str]) -> dict[str, str]:
    from roboframework.agents.env import FORBIDDEN_ENV

    return {name: value for name, value in environ.items() if name not in FORBIDDEN_ENV}


def _escape(text: str) -> str:
    return text.replace("%", "%%")


def build_units(environ: Mapping[str, str], *, python: str, working_dir: Path) -> dict[str, str]:
    """단위 파일 열두 개(다섯 예약과 quiet의 서비스와 타이머)의 이름 → 내용. 다시 학습의 폴더를 주었으면 그 살핌 둘의 넷을 뒤에
    더한다. 환경이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Deploy.md#186-단위-파일
    """
    files: dict[str, str] = {}
    exec_start = f'"{_escape(python)}" -m roboframework.services agents'

    def add(job: AgentJob) -> None:
        lines = [
            "[Unit]",
            f"Description=RoboFramework agent {job.name}",
            "",
            "[Service]",
            "Type=exec",
            f"WorkingDirectory={_escape(str(working_dir))}",
            f"ExecStart={exec_start} run {job.name}",
        ]
        # 끝난 뒤 갈래만 적는다(18.8, 18.9). 앞의 `-`는 이 명령의 실패가 단위의 결과를 바꾸지 않게 한다.
        lines.append(f"ExecStopPost=-{exec_start} ended {job.name}")
        lines += [f'Environment="{name}={_escape(value)}"' for name, value in unit_environment(job, environ).items()]
        lines += [
            "KillMode=control-group",
            "TimeoutStopSec=60s",
            f"RuntimeMaxSec={job.max_seconds}",
            "Nice=10",
            "NoNewPrivileges=yes",
            "",
        ]
        files[job.service] = "\n".join(lines)
        files[job.timer] = _timer_text(job.name, job.on_calendar(), job.service)

    for job in JOBS:
        add(job)
    quiet_service = f"{UNIT_PREFIX}{QUIET_NAME}.service"
    files[quiet_service] = "\n".join(
        [
            "[Unit]",
            "Description=RoboFramework agents: stop before the morning",
            "",
            "[Service]",
            "Type=oneshot",
            f"WorkingDirectory={_escape(str(working_dir))}",
            f"ExecStart={exec_start} quiet",
            "",
        ]
    )
    files[f"{UNIT_PREFIX}{QUIET_NAME}.timer"] = _timer_text(
        QUIET_NAME, (f"*-*-* {QUIET_AT:%H:%M}:00 Asia/Seoul",), quiet_service
    )
    if retrain_wanted(environ):
        for job in RETRAIN_JOBS:
            add(job)
    return files


def _timer_text(name: str, calendars: Sequence[str], service: str) -> str:
    lines = ["[Unit]", f"Description=RoboFramework agent {name} schedule", "", "[Timer]"]
    lines += [f"OnCalendar={calendar}" for calendar in calendars]
    lines += ["Persistent=false", "AccuracySec=1min", f"Unit={service}", "", "[Install]", "WantedBy=timers.target", ""]
    return "\n".join(lines)


def unit_names() -> tuple[str, ...]:
    """늘 설치하는 단위 파일 이름 열두 개. 골라 까는 다시 학습의 것(RETRAIN_JOBS)은 들지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    names = [name for job in JOBS for name in (job.service, job.timer)]
    return (*names, f"{UNIT_PREFIX}{QUIET_NAME}.service", f"{UNIT_PREFIX}{QUIET_NAME}.timer")


def timer_names() -> tuple[str, ...]:
    """늘 설치하는 타이머 여섯.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    return tuple(name for name in unit_names() if name.endswith(".timer"))


def unit_dir(environ: Mapping[str, str]) -> Path:
    """사용자 단위 폴더 `${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user`.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    base = environ.get("XDG_CONFIG_HOME", "").strip()
    home = environ.get("HOME", "").strip() or str(Path.home())
    return (Path(base) if base else Path(home) / ".config") / "systemd" / "user"


class ScheduleError(RuntimeError):
    """systemctl이 없거나 실패했다(종료 코드 1).

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """


@dataclass
class AgentScheduler:
    """이 도구의 단위 파일만 쓰고 지우고, systemctl --user를 그 이름에만 부른다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """

    directory: Path
    runner: Runner = run_command
    platform: str = sys.platform

    def install_commands(self, files: Mapping[str, str]) -> list[list[str]]:
        """설치할 때 부를 명령. files는 쓸 단위 파일이고, 켜는 것은 그 가운데 타이머다."""
        timers = [name for name in files if name.endswith(".timer")]
        return [["systemctl", "--user", "daemon-reload"], ["systemctl", "--user", "enable", "--now", *timers]]

    def installed(self) -> bool:
        return all((self.directory / name).exists() for name in self.known(unit_names()))

    def known(self, names: Sequence[str]) -> list[str]:
        """names에서, 뒤에 더한 예약의 것인데 단위 파일이 없는 이름을 뺀 것.

        @doc: knowledge/semantic/design/Deploy.md#185-명령
        """
        later = {name for job in _ALL_JOBS if job.name in _ADDED_LATER for name in (job.service, job.timer)}
        return [name for name in names if name not in later or (self.directory / name).exists()]

    def has_retrain(self) -> bool:
        """다시 학습의 단위 파일이 하나라도 있는가. 까는 도중에 죽어 서비스의 파일만 남은 것도 있는 것이다."""
        return any((self.directory / name).exists() for job in RETRAIN_JOBS for name in (job.service, job.timer))

    def _timers(self) -> list[str]:
        return self.known([*timer_names(), *(job.timer for job in RETRAIN_JOBS)])

    def _services(self) -> list[str]:
        return self.known([job.service for job in _ALL_JOBS])

    def install(self, files: Mapping[str, str]) -> None:
        """파일을 쓰고 타이머를 켠다. 실패하면 쓰기 전으로 되돌리고 ScheduleError나 OSError."""
        if not self.platform.startswith("linux"):
            raise ScheduleError("systemd user timers need Linux")
        before = {name: _read_or_none(self.directory / name) for name in files}
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            for name, text in files.items():
                _write_private(self.directory / name, text)
            for command in self.install_commands(files):
                self._call(command)
        except (ScheduleError, OSError):
            self._restore(before)
            raise

    def _restore(self, before: Mapping[str, bytes | None]) -> None:
        fresh = [name for name, content in before.items() if name.endswith(".timer") and content is None]
        if fresh:  # 없던 타이머만 끈다. 있던 것은 앞의 내용으로 돌아간다.
            try:
                self._call(["systemctl", "--user", "disable", "--now", *fresh])
            except ScheduleError:
                pass
        for name, content in before.items():
            path = self.directory / name
            try:
                if content is None:
                    path.unlink(missing_ok=True)
                else:
                    _write_private(path, content)
            except OSError as error:
                _LOG.error("cannot restore %s: %s", name, error)
        try:
            self._call(["systemctl", "--user", "daemon-reload"])
        except ScheduleError:
            pass

    def stop(self) -> None:
        """타이머와 서비스를 모두 멈춘다(켜짐은 그대로)."""
        self._call(["systemctl", "--user", "stop", *self._timers(), *self._services()])

    def stop_services(self) -> None:
        """서비스만 멈춘다(타이머는 그대로). 07:00의 quiet가 부른다.

        @doc: knowledge/semantic/design/Deploy.md#185-명령
        """
        self._call(["systemctl", "--user", "stop", *self._services()])

    def uninstall(self) -> None:
        """끄고 멈추고 이 도구의 파일을 지운다. systemctl이 실패해도 파일은 지우고 그 뒤 ScheduleError."""
        problems: list[str] = []
        for command in (
            ["systemctl", "--user", "disable", "--now", *self._timers()],
            ["systemctl", "--user", "stop", *self._services()],
        ):
            try:
                self._call(command)
            except ScheduleError as error:
                problems.append(str(error))
        for name in (*unit_names(), *(name for job in RETRAIN_JOBS for name in (job.service, job.timer))):
            (self.directory / name).unlink(missing_ok=True)
        try:
            self._call(["systemctl", "--user", "daemon-reload"])
        except ScheduleError as error:
            problems.append(str(error))
        if problems:
            raise ScheduleError("; ".join(problems))

    def show(self, unit: str, properties: Sequence[str]) -> dict[str, str] | None:
        """`systemctl --user show`의 값. systemctl이 없거나 실패하면 None."""
        try:
            result = self.runner(["systemctl", "--user", "show", unit, "--property=" + ",".join(properties)])
        except CommandMissingError:
            return None
        if result.returncode != 0:
            return None
        values: dict[str, str] = {}
        for line in result.stdout.splitlines():
            key, _, value = line.partition("=")
            if key in properties:
                values[key] = value
        return values

    def _call(self, command: Sequence[str]) -> CommandResult:
        try:
            result = self.runner(command)
        except CommandMissingError as error:
            raise ScheduleError(str(error)) from error
        if result.returncode != 0:
            last = (result.stderr.strip().splitlines() or [""])[-1]
            raise ScheduleError(f"{' '.join(command[:3])} failed ({result.returncode}): {last}")
        return result


def _read_or_none(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _write_private(path: Path, content: str | bytes) -> None:
    data = content.encode("utf-8") if isinstance(content, str) else content
    temporary = path.with_name(f".{path.name}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(descriptor, data)
    finally:
        os.close(descriptor)
    os.replace(temporary, path)


def _homework_dir(environ: Mapping[str, str]) -> Path | None:
    journal = environ.get(_JOURNAL, "").strip()
    return Path(journal).parent / "homework" if journal else None


Spawn = Callable[[Sequence[str], Mapping[str, str]], int]


def spawn_child(argv: Sequence[str], env: Mapping[str, str]) -> int:
    """자식을 띄워 끝날 때까지 기다리고 종료 코드를 돌려준다. SIGTERM과 SIGINT는 자식에게 넘긴다.

    넘긴 뒤 STOP_WAIT 안에 끝나지 않는 자식은 SIGKILL로 끝낸다. 신호를 받아 멈춘 것이면 자식의 코드가 0이 아닐 때
    `128+신호`이고, 자식이 신호로 죽었으면 `128+그 신호`다.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    child = subprocess.Popen(list(argv), env=dict(env))  # 인자 목록으로 부르고 셸을 쓰지 않는다

    asked: list[int] = []
    timer = threading.Timer(STOP_WAIT, child.kill)
    timer.daemon = True
    waiting = [timer]

    def _forward(signum: int, frame: FrameType | None) -> None:
        asked.append(signum)
        # 처리기가 도는 사이에 다음 신호가 끼어들 수 있다. 꺼내는 것은 나뉘지 않으므로 타이머는 한 번만 켜진다.
        try:
            waiting.pop().start()
        except IndexError:
            pass  # 이미 켰다
        if child.poll() is None:
            child.send_signal(signum)

    previous = {number: signal.signal(number, _forward) for number in (signal.SIGTERM, signal.SIGINT)}
    try:
        code = child.wait()
        if code != 0 and asked:
            return 128 + asked[0]
        return code if code >= 0 else 128 - code
    finally:
        timer.cancel()
        for number, handler in previous.items():
            signal.signal(number, handler)


def run_job(
    name: str,
    environ: Mapping[str, str],
    *,
    now: dt.datetime,
    spawn: Spawn = spawn_child,
    python: str = sys.executable,
    say: Callable[[str], None] = print,
) -> int:
    """단위가 부르는 한 번: 늦음(due_slot), 그날의 종류(AgentJob.runs_on), 막는 때(blocked_reason)를 보고
    job_environment의 새 환경으로 `python -m <모듈>`을 띄워 그 종료 코드를 돌려준다. 건너뛰면 `skipped: …`와 0.
    계산 잠금은 쥐지도 만들지도 않는다(실행기 혼자 쥔다, 18.3).

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    job = job_named(name)
    slot = due_slot(job, now)
    if slot is None:
        say(f"skipped: late (no {job.name} time within {int(job.grace.total_seconds() // 60)} minutes)")
        return EXIT_OK
    holidays: Mapping[int, frozenset[dt.date]] = {}
    holidays_file = environ.get(_HOLIDAYS, "").strip()
    try:
        if holidays_file:
            from roboframework.agents.compute import read_holidays

            holidays = read_holidays(Path(holidays_file))
        child_env = job_environment(job, environ)
    except (ValueError, OSError) as error:
        say(f"refused: {type(error).__name__}: {error}")
        return EXIT_BAD_ENV
    if not job.runs_on(slot, holidays):
        say(f"skipped: day (the {slot:%H:%M} {job.name} time is for another kind of day)")
        return EXIT_OK
    reason = blocked_reason(now, holidays)
    if reason is not None:
        say(f"skipped: blocked ({reason})")
        return EXIT_OK
    return spawn([python, "-m", job.module, *job.args], child_env)


def run_ended(
    name: str, environ: Mapping[str, str], *, now: dt.datetime, say: Callable[[str], None] = print
) -> int:
    """단위가 끝난 뒤 `ExecStopPost=`가 부르는 명령: 실패로 끝났으면 그 갈래를 기록에 남긴다. 남기지 못하면 1.

    @doc: knowledge/semantic/design/Deploy.md#188-실패로-끝난-단위의-기록
    """
    from roboframework.agents.errors import AgentFileError, AgentRefused
    from roboframework.services.agent_failures import note_ended, note_retrain_ended

    # 다시 학습의 실패는 다시 학습 폴더에만 적는다. 에이전트가 읽는 폴더에 흔적을 남기지 않는다(18.9).
    note = note_retrain_ended if name in [job.name for job in RETRAIN_JOBS] else note_ended
    try:
        noted = note(job_named(name).name, environ, now=now)
    except (AgentRefused, AgentFileError, OSError, ValueError) as error:
        say(f"cannot note the failed unit: {type(error).__name__}")
        return EXIT_FAILED
    if noted:
        say(f"noted the failed {name} unit")
    return EXIT_OK


# 07:00의 quiet 때(늦음을 보는 데만 쓴다).
_QUIET_JOB = AgentJob(QUIET_NAME, "", (QUIET_AT,), 0, "execute")


def run_quiet(*, now: dt.datetime, directory: Path, runner: Runner = run_command,
              say: Callable[[str], None] = print) -> int:
    """07:00의 멈춤: 정한 때에서 GRACE 안이면 서비스들을(directory는 단위 폴더) `systemctl --user stop`으로 멈추고, 늦었으면(잠자기에서
    깬 뒤 등) 아무것도 멈추지 않는다. 됨·건너뜀 0, systemctl이 없거나 실패 1.

    @doc: knowledge/semantic/design/Deploy.md#182-놓친-회차와-막는-때
    """
    if due_slot(_QUIET_JOB, now) is None:
        say("skipped: late (the 07:00 stop is not run late)")
        return EXIT_OK
    try:
        AgentScheduler(directory, runner).stop_services()
    except ScheduleError as error:
        say(f"error: {error}")
        return EXIT_FAILED
    say(QUIET_LINE)
    return EXIT_OK


# 실행기가 숙제 때문에 창을 열지 못한 까닭 가운데 이어지면 알릴 것(실행기의 `runs/execute/closed.jsonl`).
_CLOSED_TEXT = {"homework_lock_missing": "숙제 잠금 파일이 없음", "homework_lock_unusable": "숙제 잠금 파일을 열 수 없음",
                "homework_wanted": "사람이 건 숙제에 비켜 줌"}


def executor_closed(environ: Mapping[str, str], *, tail: int = 50) -> dict[str, Any] | None:
    """실행기가 숙제 때문에 창을 열지 못한 기록의 끝: 마지막 까닭, 끝에서 이어진 수, 마지막 시각. 기록이 없거나
    에이전트 폴더를 모르면 None. 읽기만 한다.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    folder = environ.get(_AGENTS_DIR, "").strip()
    if not folder:
        return None
    path = Path(folder) / "runs" / "execute" / "closed.jsonl"
    try:
        lines = path.read_text(encoding="utf-8").splitlines()[-tail:]
    except (OSError, UnicodeDecodeError):
        return None
    records = []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict) and isinstance(item.get("reason"), str):
            records.append(item)
    if not records:
        return None
    last = records[-1]["reason"]
    count = 0
    for item in reversed(records):
        if item["reason"] != last:
            break
        count += 1
    return {"reason": last, "text": _CLOSED_TEXT.get(last, last), "in_a_row": count, "at": records[-1].get("at")}


def _status(environ: Mapping[str, str], scheduler: AgentScheduler, now: dt.datetime) -> dict[str, Any]:
    jobs = []
    shows_retrain = bool(environ.get(_RETRAIN_DIR, "").strip()) or scheduler.has_retrain()
    for job in _ALL_JOBS if shows_retrain else JOBS:
        timer = scheduler.show(job.timer, ("ActiveState", "NextElapseUSecRealtime", "LastTriggerUSec"))
        service = scheduler.show(job.service, ("ActiveState", "Result", "ExecMainStatus"))
        jobs.append(
            {
                "name": job.name,
                "module": job.module,
                "times": [f"{moment:%H:%M}" for moment in job.times],
                "next": [moment.isoformat() for moment in next_fires(job, now)],
                "timer": timer,
                "service": service,
            }
        )
        if job.weekday is not None:
            jobs[-1]["weekday"] = _WEEKDAYS[job.weekday][1]
        jobs[-1]["installed"] = all((scheduler.directory / name).exists() for name in (job.service, job.timer))
    homework = _homework_dir(environ)
    return {
        "installed": scheduler.installed(),
        "unit_dir": str(scheduler.directory),
        "jobs": jobs,
        "compute_lock": None if homework is None else compute_lock_text(homework),
        "executor_closed": executor_closed(environ),
        **({} if (notice := layer1_notice(environ)) is None else {"layer1_notice": notice}),
    }


def run_cli(
    action: str,
    *,
    job: str | None = None,
    dry_run: bool = False,
    as_json: bool = False,
    environ: Mapping[str, str] | None = None,
    runner: Runner = run_command,
    now: dt.datetime | None = None,
    spawn: Spawn = spawn_child,
    python: str = sys.executable,
    working_dir: Path | None = None,
    say: Callable[[str], None] = print,
    platform: str = sys.platform,
) -> int:
    """`agents <install|status|stop|uninstall|run|quiet|ended|check>`. 종료 코드: 됨 0, systemctl이 없거나 실패 1, 환경이 틀림 2.

    @doc: knowledge/semantic/design/Deploy.md#185-명령
    """
    env = os.environ if environ is None else environ
    moment = now or dt.datetime.now(dt.UTC)
    scheduler = AgentScheduler(unit_dir(env), runner, platform)
    if action == "run":
        if job is None:
            say("refused: name the agent job")
            return EXIT_BAD_ENV
        return run_job(job, env, now=moment, spawn=spawn, python=python, say=say)
    if action == "ended":
        if job is None:
            say("refused: name the agent job")
            return EXIT_BAD_ENV
        return run_ended(job, env, now=moment, say=say)
    if action == "quiet":
        return run_quiet(now=moment, directory=scheduler.directory, runner=runner, say=say)
    if action == "check":
        if job != RETRAIN_JOB.name:
            say(f"refused: only {RETRAIN_JOB.name} can be checked")
            return EXIT_BAD_ENV
        from roboframework.services.retrain_ready import run_check

        return run_check(env, now=moment, as_json=as_json, say=say)
    if action == "status":
        report = _status(env, scheduler, moment)
        say(json.dumps(report, ensure_ascii=False) if as_json else _status_text(report))
        return EXIT_OK
    try:
        if action == "install":
            check_environment(env)
            files = build_units(env, python=python, working_dir=working_dir or Path.cwd())
            if RETRAIN_JOB.timer not in files and scheduler.has_retrain():
                raise ValueError(f"{_RETRAIN_DIR} is not set but unit files of the retraining are installed; set it, or run"
                                 " agents uninstall first to turn the retraining off")
            ledger = prepare_confirmation_ledger(env, dry_run=True)
            control = prepare_control(env, dry_run=True)
            notice = layer1_notice(env)
            if dry_run:
                commands = scheduler.install_commands(files)
                if as_json:
                    shown = {"unit_dir": str(scheduler.directory), "files": files, "commands": commands}
                    if ledger:
                        shown["confirmation_ledger"] = ledger
                    if control:
                        shown["agents_control"] = control
                    if notice is not None:
                        shown["layer1_notice"] = notice
                    say(json.dumps(shown, ensure_ascii=False))
                else:
                    for name, text in files.items():
                        say(f"# {scheduler.directory / name}\n{text}")
                    for line in [*ledger, *control]:
                        say(f"# {line}")
                    if notice is not None:
                        say(f"# {notice}")
                    say("# commands\n" + "\n".join(" ".join(command) for command in commands))
                return EXIT_OK
            for line in [*prepare_confirmation_ledger(env), *prepare_control(env)]:
                say(line)
            if notice is not None:
                say(notice)
            scheduler.install(files)
            say(f"installed {len(files)} units in {scheduler.directory}")
        elif action == "stop":
            scheduler.stop()
            say("stopped the agent timers and services")
        elif action == "uninstall":
            scheduler.uninstall()
            say("removed the agent units")
        else:
            say(f"refused: unknown action {action}")
            return EXIT_BAD_ENV
    except ValueError as error:
        say(f"refused: {error}")
        return EXIT_BAD_ENV
    except OSError as error:
        say(f"error: {type(error).__name__}: {error}")
        return EXIT_FAILED
    except ScheduleError as error:
        say(f"error: {error}")
        return EXIT_FAILED
    return EXIT_OK


def _status_text(report: Mapping[str, Any]) -> str:
    lines = [f"에이전트 예약: {'설치됨' if report['installed'] else '설치되지 않음'} ({report['unit_dir']})"]
    for job in report["jobs"]:
        timer = job["timer"] or {}
        service = job["service"] or {}
        lines.append(
            f"  {job['name']}: {'매주 ' + job['weekday'] + ' ' if 'weekday' in job else ''}{', '.join(job['times'])} / 다음 {job['next'][0]}"
            f" / 타이머 {timer.get('ActiveState', '?')} / 서비스 {service.get('ActiveState', '?')}"
            f" {service.get('Result', '')}".rstrip()
            + (" / 단위 파일이 없음(agents install을 다시 부른다)" if report["installed"] and not job["installed"] else "")
        )
    lines.append(f"  계산 잠금: {report['compute_lock'] or '시도 기록 폴더를 몰라 보지 않음'}")
    closed = report.get("executor_closed")
    if closed is not None:
        lines.append(f"  실행기가 숙제 때문에 쉼: {closed['text']} ({closed['in_a_row']}번 이어서, 마지막 {closed['at']})")
    if "layer1_notice" in report:
        lines.append(f"  {report['layer1_notice']}")
    return "\n".join(lines)
