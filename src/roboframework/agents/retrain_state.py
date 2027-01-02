"""한 달마다의 다시 학습의 자리, 정한 밤, 달의 상태, 관문, 알릴 일. 에이전트와 LLM은 이 모듈을 모른다.

@doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
"""

import datetime as dt
import json
import os
import re
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from roboframework.agents.compute import MARKET_HOLIDAYS_ENV, is_market_day
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.files import append_line, read_json, read_lines, trim_unfinished_line, write_json
from roboframework.agents.paths import AGENTS_DIR_ENV, agents_root
from roboframework.agents.schedule import HOMEWORK_LOCK_NAME, HOMEWORK_WANTED_NAME, RETRAIN_WANTED_NAME
from roboframework.agents.trade_round import TRADE_GATE_DIR_ENV, GateProblem, child_dirs, gate_file, read_trade_gate

# 다시 학습의 폴더를 주는 변수. 없으면 다시 학습은 꺼져 있다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
RETRAIN_DIR_ENV = "ROBOFRAMEWORK_RETRAIN_DIR"
# 모의 계좌의 정책을 판정대로 바꿀지(`off`, `auto`). 없으면 `off`다. 실전 계좌를 바꾸는 값은 없다.
# @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
RETRAIN_SWAP_ENV = "ROBOFRAMEWORK_RETRAIN_SWAP"
# 정한 밤의 수(달의 첫 거래일부터).
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
NIGHTS = 4
# 이 밤까지 자료가 갖춰지지 않으면 그달은 건너뛴다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
LAST_DATA_NIGHT = 3
# 달의 단계. 뒤의 둘은 끝난 것이고 다시 열리지 않는다.
# @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
STAGES = ("data", "training", "trained", "checked", "skipped", "closed")
_ENDED = ("skipped", "closed")
_STATE_FORMAT = "roboframework.retrain-month"
_STATE_VERSION = 1
_MAX_BYTES = 16 * 1024 * 1024
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_OPENS = dt.time(20, 55)
_ENDS = dt.time(1)
_KST = dt.timezone(dt.timedelta(hours=9))
# 함께 굴리기의 1층 모델을 두는, 그달의 폴더 안의 자리. 아침의 모델 폴더와 다르다.
# @doc: knowledge/semantic/design/EngineRetrain.md#97-함께-굴리기의-코드
SHADOW_MODELS = "shadow-models"
_TEST_FILE = "policy_test.json"
_UNTOLD = "untold.jsonl"
_UNTOLD_BROKEN = "untold.broken.jsonl"


@dataclass(frozen=True)
class RetrainPlaces:
    """다시 학습이 쓰는 자리. root는 믿는 내용을 두는 폴더이고 어떤 자식에게도 넘기지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """

    root: Path
    data_dir: Path
    journal_dir: Path
    allocation_dir: Path
    settings_file: Path
    agents_dir: Path
    trade_gate_dir: Path | None = None
    child_dirs: tuple[Path, ...] = ()
    holidays_file: Path | None = None
    trading_dir: Path | None = None
    confirmation_dir: Path | None = None
    holdout_dir: Path | None = None
    live_ledger: Path | None = None
    live_pointer: Path | None = None
    is_auto: bool = False

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "RetrainPlaces | None":
        """환경 변수에서. ROBOFRAMEWORK_RETRAIN_DIR이 없으면 None(꺼짐). 상대 경로, 링크, 에이전트 폴더나 자식이 쓸
        수 있는 폴더(잠금만 두는 `<기록 폴더>/../retrain`도)와 겹치는 폴더면 AgentRefused."""
        if not environ.get(RETRAIN_DIR_ENV, "").strip():
            return None
        found = {}
        for name in (RETRAIN_DIR_ENV, "ROBOFRAMEWORK_DATA_DIR", "ROBOFRAMEWORK_JOURNAL_DIR",
                     "ROBOFRAMEWORK_RESEARCH_SETTINGS", AGENTS_DIR_ENV):
            text = environ.get(name, "").strip()
            if not text or not Path(text).is_absolute():
                raise AgentRefused(f"{name} must be an absolute path")
            found[name] = Path(text)
        root, journal = found[RETRAIN_DIR_ENV], found["ROBOFRAMEWORK_JOURNAL_DIR"]
        agents = agents_root(environ)
        writable = child_dirs(environ)
        if root.is_symlink():
            raise AgentRefused(f"{RETRAIN_DIR_ENV} must not be a symbolic link")
        folder = root.resolve()
        for other in (agents, *writable, journal.parent / "retrain"):
            place = other.resolve()
            if folder.is_relative_to(place) or place.is_relative_to(folder):
                raise AgentRefused(f"{RETRAIN_DIR_ENV} must not overlap a folder that the agents can write")
        swap = environ.get(RETRAIN_SWAP_ENV, "").strip() or "off"
        if swap not in ("off", "auto"):
            raise AgentRefused(f"{RETRAIN_SWAP_ENV} must be off or auto")

        def optional(name: str) -> Path | None:
            text = environ.get(name, "").strip()
            if text and not Path(text).is_absolute():
                raise AgentRefused(f"{name} must be an absolute path")
            return Path(text) if text else None

        gate = environ.get(TRADE_GATE_DIR_ENV, "").strip()
        allocation = environ.get("ROBOFRAMEWORK_ALLOCATION_DIR", "").strip()
        return cls(root=root, data_dir=found["ROBOFRAMEWORK_DATA_DIR"], journal_dir=journal,
                   allocation_dir=Path(allocation) if allocation else journal.parent / "allocations",
                   settings_file=found["ROBOFRAMEWORK_RESEARCH_SETTINGS"], agents_dir=agents,
                   trade_gate_dir=Path(gate) if gate and Path(gate).is_absolute() else None, child_dirs=writable,
                   holidays_file=optional(MARKET_HOLIDAYS_ENV), trading_dir=optional("ROBOFRAMEWORK_TRADING_DIR"),
                   confirmation_dir=optional("ROBOFRAMEWORK_CONFIRMATION_DIR"),
                   holdout_dir=optional("ROBOFRAMEWORK_HOLDOUT_DIR"),
                   live_ledger=optional("ROBOFRAMEWORK_LIVE_LEDGER_DIR"),
                   live_pointer=optional("ROBOFRAMEWORK_LIVE_POLICY_POINTER"), is_auto=swap == "auto")

    @property
    def live(self) -> Path:
        """가리키는 파일과 정책의 폴더(3.5)."""
        return self.root / "live"

    @property
    def homework_lock(self) -> Path:
        """숙제와 함께 쓰는 계산 잠금."""
        return self.journal_dir.parent / "homework" / HOMEWORK_LOCK_NAME

    @property
    def homework_wanted(self) -> Path:
        """숙제가 계산 잠금을 기다린다는 표시."""
        return self.journal_dir.parent / "homework" / HOMEWORK_WANTED_NAME

    @property
    def retrain_wanted(self) -> Path:
        """다시 학습이 계산 잠금을 기다린다는 표시."""
        return self.journal_dir.parent / "retrain" / RETRAIN_WANTED_NAME

    def work(self, month: str) -> Path:
        """그달의 상태, 사본, 예측 모델, 배우는 정책의 폴더."""
        return self.root / "work" / month


@dataclass(frozen=True)
class RetrainNight:
    """정한 밤 하나: 달, 몇째 거래일의 밤인지, 그 거래일, 배울 자료의 끝(지난달의 마지막 거래일), 여닫는 시각(KST).

    calendar_known이 거짓이면 휴장일 파일이 이번 달이나 지난달의 해를 몰라 날을 믿을 수 없다(잠금은 쥐고 배우지는 않음).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """

    month: str
    number: int
    day: dt.date
    training_end: dt.date
    opens: dt.datetime
    ends: dt.datetime
    calendar_known: bool


def retrain_night(moment: dt.datetime, holidays: Mapping[int, frozenset[dt.date]]) -> RetrainNight | None:
    """moment가 든 정한 밤(달의 첫 거래일 넷의 20:55부터 다음 날 01:00까지). 없으면 None. 그해를 모르는 평일은 거래일로 센다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    local = moment.astimezone(_KST)
    for day in (local.date(), local.date() - dt.timedelta(days=1)):
        opens = dt.datetime.combine(day, _OPENS, _KST)
        ends = dt.datetime.combine(day + dt.timedelta(days=1), _ENDS, _KST)
        if not opens <= local < ends or is_market_day(day, holidays) is False:
            continue
        first = day.replace(day=1)
        number = sum(is_market_day(first + dt.timedelta(days=offset), holidays) is not False for offset in range(day.day))
        if number > NIGHTS:
            continue
        last = first - dt.timedelta(days=1)
        while is_market_day(last, holidays) is False:
            last -= dt.timedelta(days=1)
        return RetrainNight(f"{day:%Y-%m}", number, day, last, opens, ends,
                            {day.year, (first - dt.timedelta(days=1)).year} <= set(holidays))
    return None


@dataclass(frozen=True, kw_only=True)
class MonthState:
    """그달의 상태(`work/<달>/state.json`). files는 사본의 파일마다 SHA-256, trial_count는 첫 밤에 굳힌 시도 수, running은
    도는 중인 배우기(끊겼는지 알려고 부르기 앞에 적음), died는 stuck_at의 걸음에서 죽은 수, problems는 밤마다 배우지 못한 까닭, check는 검사(4절)를 지난 정책의 지문과 잰 값이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """

    month: str
    training_end: str
    stage: str = "data"
    reason: str | None = None
    test_id: str | None = None
    trial_count: int | None = None
    files: Mapping[str, str] | None = None
    parallel: int = 3
    running: str | None = None
    died: int = 0
    stuck_at: str | None = None
    problems: Mapping[str, str] = field(default_factory=dict)
    check: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        texts = (self.reason, self.test_id, self.running, self.stuck_at)
        if not isinstance(self.month, str) or not _MONTH.fullmatch(self.month) or self.stage not in STAGES or \
                any(item is not None and not isinstance(item, str) for item in texts):
            raise ValueError("wrong text")
        dt.date.fromisoformat(self.training_end)
        for value, least in ((self.trial_count or 0, 0), (self.parallel, 1), (self.died, 0)):
            if type(value) is not int or value < least:
                raise ValueError("wrong number")
        for items in (self.files or {}, self.problems):
            if not isinstance(items, Mapping) or not all(isinstance(value, str) for value in items.values()):
                raise ValueError("wrong map")
        if (self.stage in _ENDED) != (self.reason is not None):
            raise ValueError("a reason belongs to an ended month")
        if self.check is not None and not (isinstance(self.check, Mapping) and isinstance(self.check.get("fingerprint"), str)
                                           and dt.date.fromisoformat(self.check["on"])):
            raise ValueError("wrong check")
        if self.stage == "checked" and self.check is None:
            raise ValueError("a checked policy needs its check")
        if self.stage in ("training", "trained", "checked") and (self.files is None or self.trial_count is None or not self.test_id):
            raise ValueError("learning needs the copy, the number of trials and the test")

    @property
    def ended(self) -> bool:
        """건너뛰었거나 닫혀 그달에는 더 하지 않는가."""
        return self.stage in _ENDED


def read_month(places: RetrainPlaces, month: str) -> MonthState | None:
    """그달의 상태. 없으면 None, 깨졌거나 다른 달의 것이면 AgentFileError(처음부터 다시 하지 않는다).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    found = read_json(places.work(month) / "state.json", _MAX_BYTES)
    if found is None:
        return None
    try:
        names = {item.name for item in fields(MonthState)}
        if (found.pop("format"), found.pop("format_version")) != (_STATE_FORMAT, _STATE_VERSION) or set(found) != names:
            raise ValueError("unknown format")
        state = MonthState(**found)
        if state.month != month:
            raise ValueError("another month")
    except (AttributeError, KeyError, TypeError, ValueError):
        raise AgentFileError(f"the retrain state of {month} is broken") from None
    return state


def write_month(places: RetrainPlaces, state: MonthState) -> None:
    """그달의 상태를 바꿔치기로 쓴다. 끝난 달(건너뜀, 닫힘)이면 그 뒤에 사본을 지운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    write_json(places.work(state.month) / "state.json",
               {"format": _STATE_FORMAT, "format_version": _STATE_VERSION, **asdict(state)})
    if state.ended:
        drop_copy(places, state.month)


def drop_copy(places: RetrainPlaces, month: str) -> None:
    """그달의 사본(뜨다 만 것도)을 지운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    for name in ("data", "data.part"):
        if (places.work(month) / name).exists():
            shutil.rmtree(places.work(month) / name)


def tidy_months(places: RetrainPlaces, month: str, at: dt.datetime) -> None:
    """month 앞의 달을 정리한다: 다 배우지 못한 채 남은 달(마지막 밤에 꺼져 있었음)은 `not_finished`로 건너뛴 것으로 하고,
    끝난 달은 상태만 남긴다. 다 배우거나 검사를 지난 달은 판정이 끝날 때까지 사본과 함께 굴리기의 1층 모델만 지운다. 그래서 사본은 많아야 하나다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    parent = places.root / "work"
    for folder in sorted(parent.iterdir()) if parent.is_dir() else ():
        if not _MONTH.fullmatch(folder.name) or folder.name >= month or folder.is_symlink():
            continue
        try:
            state = read_month(places, folder.name)
        except AgentFileError:
            state = None  # 깨진 것은 사람이 보게 두고 사본만 지운다.
        if state is not None and state.stage in ("data", "training"):
            state = end_month(places, state, "skipped", "not_finished", at)
        drop_copy(places, folder.name)
        shutil.rmtree(folder / SHADOW_MODELS, ignore_errors=True)
        if state is not None and state.ended:
            for item in folder.iterdir():
                if item.is_dir() and not item.is_symlink():
                    shutil.rmtree(item)


def end_month(places: RetrainPlaces, state: MonthState, stage: str, reason: str, at: dt.datetime, *,
              tell: bool = True) -> MonthState:
    """그달을 건너뛰거나(`skipped`) 닫는다(`closed`). tell이 거짓이면 이미 알린 까닭이라 따로 적지 않는다. 알릴 일을 먼저 적어, 사이에 끊겨도 알림을 잃지 않는다(같은 것은 한 번만).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    if tell:
        tell_later(places, f"{stage}:{state.month}", reason, at)
    ended = replace(state, stage=stage, reason=reason, running=None)
    write_month(places, ended)
    return ended


def _notices(places: RetrainPlaces) -> tuple[Path, Sequence[Mapping[str, Any]]]:
    path = places.root / "notices.jsonl"
    trim_unfinished_line(path)
    return path, read_lines(path, _MAX_BYTES)


def tell_once(places: RetrainPlaces, key: str, code: str, at: dt.datetime) -> bool:
    """알릴 일(`notices.jsonl`)에 key의 줄이 없을 때만 적는다. 보내는 것은 봇이다(단계 7).

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    path, lines = _notices(places)
    if any(line.get("key") == key for line in lines):
        return False
    append_line(path, {"key": key, "code": code, "at": at.isoformat()})
    return True


def tell_later(places: RetrainPlaces, key: str, code: str, at: dt.datetime) -> None:
    """이미 한 일을 알린다. `notices.jsonl`이 깨져 적을 수 없으면 `untold.jsonl`에 두고, 다음 살핌이 옮겨 적는다. 사람의 되돌리기와
    막기가 깨진 알림에 막히지 않고, 답도 잃지 않게 한다. 그 파일에 깨진 줄이 섞여 있어도 덧붙인다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    try:
        tell_once(places, key, code, at)
    except (AgentFileError, ValueError):
        path = places.root / _UNTOLD
        # 줄바꿈 없이 끝난 줄에 새 줄이 붙지 않게 한다. 잘라 내지 않는다(읽히는 줄일 수 있음).
        if path.is_file() and not path.is_symlink() and path.read_bytes()[-1:] not in (b"", b"\n"):
            with path.open("ab") as stream:
                stream.write(b"\n")
        if not any(line["key"] == key for line in _read_untold(path)[0]):
            append_line(path, {"key": key, "code": code, "at": at.isoformat()})


def _read_untold(path: Path) -> tuple[list[Mapping[str, str]], list[bytes]]:
    """`untold.jsonl`의 읽히는 줄과 깨진 줄. 줄바꿈 없이 끝난 마지막 줄도 깨진 줄로 본다."""
    good, broken = [], []
    for raw in path.read_bytes().splitlines() if path.is_file() and not path.is_symlink() else ():
        try:
            line = json.loads(raw)
            if not all(isinstance(line[name], str) for name in ("key", "code", "at")):
                raise ValueError("wrong line")
            dt.datetime.fromisoformat(line["at"])
        except (KeyError, RecursionError, TypeError, ValueError):
            broken.append(raw)
        else:
            good.append(line)
    return good, [raw for raw in broken if raw.strip()]


def tell_untold(places: RetrainPlaces, at: dt.datetime) -> None:
    """`untold.jsonl`의 줄을 알릴 일로 옮긴다. 아직 적을 수 없으면 그대로 둔다. 옮기다 끊겨도 같은 줄은 한 번이다. 깨진 줄은
    `untold.broken.jsonl`에 덧붙여 남기고 알린다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    path = places.root / _UNTOLD
    good, broken = _read_untold(path)
    try:
        for line in good:
            tell_once(places, line["key"], line["code"], dt.datetime.fromisoformat(line["at"]))
        if broken:
            tell_once(places, f"untold_broken:{at.astimezone(_KST):%Y-%m-%d}", "broken", at)
    except (AgentFileError, ValueError):
        return
    if broken:
        with (places.root / _UNTOLD_BROKEN).open("ab") as aside:
            aside.write(b"".join(raw + b"\n" for raw in broken))
            aside.flush()
            os.fsync(aside.fileno())
    if good or broken:
        path.unlink()


def tell_change(places: RetrainPlaces, key: str, code: str | None, at: dt.datetime) -> bool:
    """key의 마지막 까닭과 다를 때만 적는다(code가 None이면 풀림). 처음부터 탈이 없었으면 적지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    path, lines = _notices(places)
    last = next((line.get("code") for line in reversed(lines) if line.get("key") == key), "ok")
    if last == (code or "ok"):
        return False
    append_line(path, {"key": key, "code": code or "ok", "at": at.isoformat()})
    return True


def last_told(places: RetrainPlaces, key: str) -> dt.datetime | None:
    """key를 마지막으로 알린 때. 알린 적이 없으면 None.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    lines = _notices(places)[1]
    return next((dt.datetime.fromisoformat(line["at"]) for line in reversed(lines) if line.get("key") == key), None)


def tell_again(places: RetrainPlaces, key: str, code: str, at: dt.datetime) -> None:
    """같은 까닭이라도 다시 적는다. 언제 다시 알릴지는 부르는 쪽이 last_told로 정한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    append_line(_notices(places)[0], {"key": key, "code": code, "at": at.isoformat()})


@dataclass(frozen=True)
class Registered:
    """등록된 정책(가리키는 파일)에서 다시 배우기에 쓰는 것: 운용 시도와 1층의 번호, 시험의 ID와 폴더, 바퀴, 씨앗의 수, 설정의
    ID, 앞쪽 자료의 첫날, 정책의 폴더.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """

    trial: int
    attempt: int
    test_id: str
    test_folder: Path
    rounds: int
    seeds: tuple[int, ...]
    setting_id: str
    settings_id: str
    early_start: dt.date
    folder: Path


def read_registered(places: RetrainPlaces, day: dt.date) -> Registered | None:
    """운용에 쓰는 정책의 등록. 가리키는 파일이 없으면 None, 읽을 수 없거나 정책·운용 시도·1층과 어긋나면 ValueError.

    읽고 맞추는 것은 아침의 목표와 같은 함수다. 성적은 옮기지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    from roboframework.experiments.journal import ExperimentJournal
    from roboframework.experiments.policy_pointer import (
        POINTER_FILE,
        POLICIES_FOLDER,
        read_deployed_policy,
        read_policy_pointer,
    )

    path = places.live / POINTER_FILE
    if not path.exists() and not path.is_symlink():
        return None
    from roboframework.agents.retrain_pointer import read_pointer

    try:
        read_pointer(places)  # 바꾸는 쪽이 읽을 수 없는 파일이면 목표는 나와도 깨진 등록이다.
    except AgentFileError as error:
        raise ValueError(str(error)) from None
    pointed = read_policy_pointer(places.live, ExperimentJournal(places.allocation_dir), day)
    policy = read_deployed_policy(places.live / POLICIES_FOLDER / pointed.shown["policy"])
    try:
        document = policy.document
        test_folder = Path(document["based_on"]["test_folder"])
        rounds, seeds = document["rounds"], tuple(document["seeds"])
        early = dt.date.fromisoformat(document["based_on"]["early_data"]["start"])
        if type(rounds) is not int or rounds < 1 or seeds != policy.request.seeds:
            raise ValueError("wrong rounds or seeds")
        if not test_folder.is_absolute() or test_folder.name != policy.test_id[:12]:
            raise ValueError("wrong test folder")
    except (KeyError, TypeError) as error:
        raise ValueError(f"the registered policy lacks {error}") from None
    return Registered(trial=pointed.trial, attempt=pointed.attempt, test_id=policy.test_id, test_folder=test_folder,
                      rounds=rounds, seeds=seeds, setting_id=policy.setting.id, settings_id=pointed.settings_id,
                      early_start=early, folder=places.live / POLICIES_FOLDER / pointed.shown["policy"])


def closed_gate(places: RetrainPlaces, registered: Registered | None, now: dt.datetime) -> str | None:
    """관문이 닫힌 까닭(7절). 층의 표시가 없거나(`gate_missing`) 깨졌거나(`gate_broken`) 한 층이라도 통과가 아니면
    (`layer1_not_passed`, `layer2_not_passed`), 등록된 정책의 두 구간 시험이 없거나(`test_missing`) 통과가 아니면
    (`test_not_passed`) 그 까닭, 열렸으면 None. 시험 파일에서는 통과 여부만 읽는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    try:
        passed = read_trade_gate(gate_file(places.trade_gate_dir, places.agents_dir, places.child_dirs), now=now)
    except GateProblem as problem:
        return problem.code
    for number, layer in enumerate(passed, start=1):
        if not layer:
            return f"layer{number}_not_passed"
    if registered is None:
        return None
    try:
        test = read_json(registered.test_folder / _TEST_FILE, _MAX_BYTES)
    except AgentFileError:
        return "test_missing"
    if not isinstance(test, dict) or test.get("id") != registered.test_id:
        return "test_missing"
    return None if test.get("passed") is True else "test_not_passed"


def gate_was_open(places: RetrainPlaces, month: str) -> bool:
    """그달 내내 관문이 닫힌 것을 본 적이 없는가(알릴 일의 `gate` 줄로 봄).

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before = "ok"
    for line in _notices(places)[1]:
        if line.get("key") != "gate":
            continue
        seen = f"{dt.datetime.fromisoformat(line['at']).astimezone(_KST):%Y-%m}"
        if seen > month:
            break
        if seen == month and line["code"] != "ok":
            return False
        before = line["code"] if seen < month else before
    return before == "ok"
