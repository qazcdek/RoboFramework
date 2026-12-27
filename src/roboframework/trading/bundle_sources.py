"""묶음의 한 달이 밖에서 받는 답을 실험 쪽에 잇는다: 목표 파일의 선택과 설정, 날마다의 자격, 남은 순수익 견줌의 답.

실험 쪽은 `bundle` 명령과 실전 회차의 견줌이 부를 때만 올린다. 모의 회차와 매매 서비스는 이 모듈을 가져오지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
"""

import json
import shlex
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_month import (
    Bundle,
    MonthComparison,
    MonthQuestion,
    MonthSources,
    Qualification,
    TradingDayCalendar,
    read_bundle,
    same_bundle,
)
from roboframework.trading.live_ledger import read_ledger

_JOURNAL = "ROBOFRAMEWORK_JOURNAL_DIR"
_ALLOCATIONS = "ROBOFRAMEWORK_ALLOCATION_DIR"
_LEDGERS = {
    "prediction_confirmations": "ROBOFRAMEWORK_CONFIRMATION_DIR",
    "portfolio_confirmations": "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
    "locked_tests": "ROBOFRAMEWORK_HOLDOUT_DIR",
}
_ANSWERS = "ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR"
_SETTINGS = "ROBOFRAMEWORK_RESEARCH_SETTINGS"
_DATA = "ROBOFRAMEWORK_DATA_DIR"
_TARGETS = "ROBOFRAMEWORK_TARGETS_DIR"
_MODELS = "ROBOFRAMEWORK_TARGETS_MODELS_DIR"
_AGENTS = "ROBOFRAMEWORK_AGENTS_DIR"
_HOLIDAYS = "ROBOFRAMEWORK_MARKET_HOLIDAYS"
_POINTER = "ROBOFRAMEWORK_POLICY_POINTER"
_LIVE_LEDGER = "ROBOFRAMEWORK_LIVE_LEDGER_DIR"
_LIVE_TARGETS = "ROBOFRAMEWORK_LIVE_TARGETS_DIR"
_LIVE_POINTER = "ROBOFRAMEWORK_LIVE_POLICY_POINTER"
# 판정을 시작하는 때(EngineRetrain.md 5.3): 다음 달 첫 거래일 18:10. 이때까지 시작한 시도의 수를 셈에 쓴다.
_JUDGED_AT = time(18, 10, tzinfo=ZoneInfo("Asia/Seoul"))


def _choices(file: Mapping[str, Any]) -> Mapping[str, object] | None:
    from roboframework.experiments import candidates

    found = candidates.read_bundle(file).portfolios
    if any(item is None for item in found.values()):
        return None
    # 후보 ID는 이름에 넣지 않는다. 같은 전략을 다시 확인해도 같은 묶음이다.
    return {name: item.resolved for name, item in found.items()}  # type: ignore[union-attr]


def _setting(file: Mapping[str, Any]) -> object | None:
    from roboframework.experiments import candidates

    return candidates.read_bundle(file).rule_setting


def read_target_bundle(file: Mapping[str, Any], paths: AccountPaths, calendar: TradingDayCalendar) -> Bundle:
    """목표 파일 하나의 묶음. 한 달을 셀 때와 같은 이름이다. 실전 회차가 장부의 묶음과 견줄 때 쓴다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    return read_bundle(file, MonthSources(paths=paths, calendar=calendar, choices=_choices, setting=_setting))


def month_sources(
    paths: AccountPaths,
    calendar: TradingDayCalendar,
    environ: Mapping[str, str],
    *,
    live_targets: Callable[[str], Path | None] | None = None,
) -> MonthSources:
    """실험 쪽을 이은 자료. 주지 않은 장부는 모름이고, 절대 경로가 아니면 변수의 이름을 담은 ValueError다.

    실전 장부의 폴더를 정하면 live와 그달 실전의 목표 파일을 거기서 읽는다. 정하지 않으면 실전이 없는 것이다. live_targets는 달을
    받아 그 목표 파일을 주는 함수를 바꿔 끼울 때 쓴다. 순수익은 남은 답만 읽고 굴리지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    @doc: knowledge/semantic/design/EngineLive.md#61-장부의-코드
    """
    from roboframework.experiments import candidates

    journal = _folder(environ, _JOURNAL)
    allocations = _folder(environ, _ALLOCATIONS)
    ledgers = {name: _folder(environ, variable) for name, variable in _LEDGERS.items()}
    live_ledger, live_copies, live_pointer = (_folder(environ, name) for name in (_LIVE_LEDGER, _LIVE_TARGETS, _LIVE_POINTER))
    if live_ledger is None and (live_copies is not None or live_pointer is not None):
        # 장부만 빠뜨리면 "실전 없음"으로 세어 진 달이 틀리게 굳는다.
        raise ValueError(f"{_LIVE_LEDGER} is not set although {_LIVE_TARGETS} or {_LIVE_POINTER} is")

    def qualify(files: Mapping[date, Mapping[str, Any]]) -> Mapping[date, Qualification] | None:
        if journal is None:
            return None
        bundles = {}
        for day, file in files.items():
            try:
                bundles[day] = candidates.read_bundle(file)
            except ValueError:
                continue  # 그날만 모름이다
        sources = candidates.CandidateSources(
            journal=journal,
            allocations=allocations or journal.parent / "allocations",
            targets=paths.service_targets_dir,  # 이 판정은 목표 폴더를 읽지 않는다
            policy_tests=journal.parent / "policy_tests",
            **ledgers,
        )
        return {day: _qualification(found) for day, found in candidates.judge_bundles(sources, bundles).items()}

    found = MonthSources(paths=paths, calendar=calendar, choices=_choices, setting=_setting, qualify=qualify)
    if live_ledger is not None:
        found = replace(found, live=lambda month: read_ledger(live_ledger).month_bundle(month, calendar))
        if live_targets is None:
            live_targets = lambda month: _live_targets(live_copies, found, month)  # noqa: E731
    # 셋을 모두 주어야 견준다. 쓰지 않을 때는 다른 폴더의 변수가 틀려도 막지 않는다.
    is_used = all(environ.get(name, "").strip() for name in (_ANSWERS, _SETTINGS, _JOURNAL))
    place = _folder if is_used else _shown
    places = _Places(
        journal=journal,
        allocations=allocations or (None if journal is None else journal.parent / "allocations"),
        ledgers=ledgers,
        answers=place(environ, _ANSWERS),
        settings=place(environ, _SETTINGS),
        data=_shown(environ, _DATA),
        targets=place(environ, _TARGETS) or (None if journal is None else journal.parent / "targets"),
        models=place(environ, _MODELS),
        agents=place(environ, _AGENTS),
        holidays=_shown(environ, _HOLIDAYS),
        live=place(environ, _POINTER),
        live_pointer=live_pointer,
        live_records=tuple(folder for folder in (live_ledger, live_copies, live_pointer) if folder is not None),
    )
    if is_used:
        # 틀린 설정(읽을 수 없는 연구 설정, 겹친 폴더)은 달을 세기 앞에 알린다.
        _return_sources(places, paths, calendar, None, None)

    def compare(question: MonthQuestion) -> MonthComparison:
        try:
            with _doing("comparing the two bundles"):
                return _compare(places, found, live_targets, question)
        except _Unknown as unknown:
            return unknown.answer

    return replace(found, compare=compare)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Places:
    journal: Path | None
    allocations: Path | None
    ledgers: Mapping[str, Path | None]
    answers: Path | None
    settings: Path | None
    data: Path | None
    targets: Path | None
    models: Path | None
    agents: Path | None
    holidays: Path | None
    # 모의와 실전의 다시 배운 정책의 폴더, 답의 폴더가 겹치지 않아야 할 실전의 폴더들.
    live: Path | None
    live_pointer: Path | None
    live_records: tuple[Path, ...]


class _Unknown(Exception):
    """견줌의 답을 모른다. 까닭의 이름과 사람이 볼 글을 담는다."""

    def __init__(self, reason: str, message: str, **values: Any) -> None:
        super().__init__(message)
        self.answer = MonthComparison(is_larger=None, reason=reason, message=message, **values)


class _NotAnswered(Exception):
    """남은 답이 없어 기록을 열려고 했다. 여기서 멈춰 두 계좌를 굴리지 않게 한다."""


@contextmanager
def _doing(what: str) -> Iterator[None]:
    """뜻밖의 실패를 무엇을 하다 났는지와 예외의 종류, 파일을 담은 모름으로 바꾼다. 예외의 글은 내용이 샐 수 있어 싣지 않는다."""
    from roboframework.storage.files import StorageError

    try:
        yield
    except (_Unknown, _NotAnswered):
        raise
    except Exception as error:  # noqa: BLE001 - 어떤 실패든 모름이다
        kind = type(error.__cause__ or error).__name__
        if isinstance(error, StorageError):
            what = f"{what}: {str(error).split(': ')[0]}"  # "cannot read <파일>"까지
        elif isinstance(error, ImportError):
            what = f"{what}: the module {error.name} is missing"
        elif isinstance(error, OSError) and error.filename is not None:
            what = f"{what}: {error.filename}"
        raise _Unknown("unknown", f"failed while {what} ({kind})") from error


class _Closed:
    """폴더의 자리만 아는 시도 기록. 열려고 하면 _NotAnswered다.

    견줌은 남은 답이 없을 때만 기록을 연다. 답을 셈하는 새 프로세스와 답의 폴더에 쓰는 일은 모두 그 뒤다.
    """

    def __init__(self, directory: Path) -> None:
        self.directory = directory

    def __getattr__(self, name: str) -> Any:
        raise _NotAnswered(name)


class _Calendar:
    """직전 거래일을 묻는 달력. 모르는 해는 실험 쪽의 CalendarUnknown이다."""

    def __init__(self, calendar: TradingDayCalendar) -> None:
        self._calendar = calendar

    def previous_trading_day(self, day: date) -> date:
        from roboframework.experiments.trading_days import CalendarUnknown

        try:
            day -= timedelta(days=1)
            while not self._calendar.is_trading_day(day):
                day -= timedelta(days=1)
        except Exception as error:  # noqa: BLE001 - 달력마다 모르는 해의 예외가 다르다
            raise CalendarUnknown(f"the trading days around {day} are not known: {error}") from None
        return day


def _return_sources(
    places: _Places, paths: AccountPaths, calendar: TradingDayCalendar, roll_start: date | None, retrain_days: int | None
) -> Any:
    """남은 답만 읽을 수 있는 자료. 연구 설정을 읽을 수 없거나 답의 폴더가 다른 폴더와 겹치면 ValueError다."""
    from roboframework.backtest import ResearchSettings
    from roboframework.experiments.bundle_returns import ReturnSources

    def never(*_: object) -> Any:
        raise _NotAnswered("prices")

    try:
        settings = ResearchSettings.from_json(places.settings.read_text(encoding="utf-8"))  # type: ignore[union-attr]
    except (OSError, KeyError, TypeError, ValueError) as error:
        raise ValueError(f"{_SETTINGS} cannot be read: {error!r}") from None
    apart = (paths.folder, places.targets, places.models, places.agents, *places.ledgers.values(), *places.live_records)
    roll = {} if roll_start is None or retrain_days is None else {"roll_start": roll_start, "retrain_days": retrain_days}
    return ReturnSources(
        journal=_Closed(places.journal),  # type: ignore[arg-type]
        allocations=_Closed(places.allocations),  # type: ignore[arg-type]
        settings=settings,
        load_data=never,
        provisional_days=never,
        calendar=_Calendar(calendar),
        answers=places.answers,  # type: ignore[arg-type]
        apart=[place for place in apart if place is not None],
        **roll,
    )


def _compare(
    places: _Places, sources: MonthSources, live_targets: Callable[[str], Path | None] | None, question: MonthQuestion
) -> MonthComparison:
    """남은 답을 읽는다. 없으면 돌릴 명령을 담은 모름이고, 두 계좌를 굴리지 않는다."""
    from roboframework.experiments import bundle_returns, candidates

    needed = {_ANSWERS: places.answers, _SETTINGS: places.settings, _JOURNAL: places.journal}
    if missing := [name for name, place in needed.items() if place is None]:
        raise _Unknown("not_set", f"{', '.join(missing)} is not set")
    with _doing("asking for the targets file of the live bundle"):
        first = None if live_targets is None else live_targets(question.month)
    if first is None:
        raise _Unknown("no_live_targets", f"the targets file of the live bundle in {question.month} is not known")
    with _doing(f"reading the live targets file {first}"):
        live = json.loads(first.read_text(encoding="utf-8"))
        is_same = same_bundle(read_bundle(live, sources), question.live)
    if is_same is not True:
        raise _Unknown("live_targets_differ", "the targets file of the live account has another bundle")
    new: Mapping[str, Any] = question.day.file or {}
    # 아침의 목표와 같은 값으로 굴리도록 목표 파일에 적힌 것을 쓴다.
    rolls = [tuple((file.get("allocation") or {}).get(name) for name in ("roll_start", "retrain_days")) for file in (live, new)]
    if rolls[0] != rolls[1] or None in rolls[1]:
        raise _Unknown("roll_differs", "the two targets files do not say the same roll_start and retrain_days")
    with _doing("reading roll_start of the targets files"):
        roll_start, retrain_days = date.fromisoformat(rolls[1][0]), rolls[1][1]
    with _doing(f"reading the research settings {places.settings}"):
        asked = _return_sources(places, sources.paths, sources.calendar, roll_start, retrain_days)
    if not live.get("settings_id") == new.get("settings_id") == asked.settings.id:
        raise _Unknown("settings_differ", f"{_SETTINGS} is not the one that made the two targets files")
    with _doing("reading the policy names of the targets files"):
        policies = (_policy_folder(places.live_pointer, _LIVE_POINTER, live), _policy_folder(places.live, _POINTER, new))
    with _doing(f"counting the attempts in {places.journal}"):
        count = _trial_count(places.journal, question.judged_on)  # type: ignore[arg-type]
    if not count:
        raise _Unknown("unknown", f"no attempt in {places.journal} had started when the judgment began")
    try:
        found = bundle_returns.compare_bundles(
            asked,
            candidates.read_bundle(live),
            candidates.read_bundle(new),
            date.fromisoformat(f"{question.month}-01"),
            first_policy=policies[0],
            second_policy=policies[1],
            trial_count=count,
        )
    except _NotAnswered:
        second = sources.paths.service_targets_dir / f"{question.day.day.isoformat()}.json"
        is_full = any((file.get("full_history") or {}).get("used") == "full" for file in (live, new))
        command = _command(places, first, second, question.month, count, rolls[1], is_full, policies)
        raise _Unknown("no_answer", "not compared yet; run the command", trial_count=count, command=command) from None
    except bundle_returns.ComparisonRefused as refused:
        raise _Unknown(refused.reason.value, str(refused), trial_count=count) from None
    if found.trial_count != count:
        raise _Unknown(
            "trial_count_differs",
            f"the saved answer {found.question[:16]} was computed with trial_count {found.trial_count}, not {count}",
            trial_count=count,
        )
    return MonthComparison(
        is_larger=found.second_is_larger,
        first_return=found.first.net_return,
        second_return=found.second.net_return,
        difference=float(found.second.growth - found.first.growth),
        luck_width=found.luck_width,
        days=len(found.days),
        trial_count=found.trial_count,
    )


def _live_targets(copies: Path | None, sources: MonthSources, month: str) -> Path | None:
    """그달 실전 묶음과 같은 목표의 사본 가운데 가장 늦은 날의 것. 읽을 수 없거나, 같은지 모르거나, 실전 계좌의 것이 아닌 사본을
    만나면 앞날의 것으로 대신하지 않고 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    if copies is None:
        raise _Unknown("not_set", f"{_LIVE_TARGETS} is not set")
    asked = sources.live(month)
    for path in sorted(copies.glob(f"{month}-[0-9][0-9].json"), reverse=True):
        with _doing(f"reading the live targets file {path}"):
            file = json.loads(path.read_text(encoding="utf-8"))
            if file.get("account") != AccountMode.LIVE.value or file["day"] != path.stem:
                raise _Unknown("unknown", f"{path} is not the targets file of the live account on that day")
            if file["experiment_id"] is None or file.get("allocation") is None:
                continue  # 현금의 날
            is_same = same_bundle(read_bundle(file, sources), asked) if isinstance(asked, Bundle) else None
            if is_same is None:
                raise _Unknown("unknown", f"the bundle of {path} is not known")
        if is_same:
            return path
    return None


def _policy_folder(pointer: Path | None, variable: str, file: Mapping[str, Any]) -> Path | None:
    """목표가 가리키는 파일의 정책(EngineRetrain.md 3.5)으로 만들어졌으면 그 정책의 폴더. 운용 시도의 정책이면 None. pointer는 그
    계좌의 가리키는 파일이 있는 폴더, variable은 그것을 정하는 변수다."""
    allocation = file.get("allocation") or {}
    if allocation.get("source") != "deployed":
        return None
    name = allocation["deployed"]["policy"]
    if pointer is None:
        raise _Unknown("not_set", f"{variable} is not set, so the folder of the retrained policy is not known")
    if not isinstance(name, str) or not name or name != Path(name).name or name == "..":
        raise _Unknown("unknown", "the targets file does not name a policy folder")
    folder = pointer / "policies" / name
    if not folder.is_dir():
        # 가리키는 파일의 폴더는 지금 것과 바로 앞 것만 남는다.
        raise _Unknown("policy_gone", f"{folder} is not there")
    return folder


def _trial_count(journal: Path, judged_on: date) -> int:
    """판정을 시작할 때까지 시작한 시도의 수. 시도는 지우지 않으므로 언제 세어도 같다."""
    from roboframework.experiments.journal import ExperimentJournal

    limit = datetime.combine(judged_on, _JUDGED_AT)
    return sum(attempt.started_at <= limit for attempt in ExperimentJournal(journal).attempts())


def _command(
    places: _Places, first: Path, second: Path, month: str, count: int, roll: tuple[Any, ...], is_full: bool,
    policies: tuple[Path | None, Path | None],
) -> str:
    """사람이 한 번 돌릴 명령. 모르는 자리는 `<이름>`으로 남긴다."""
    given: list[tuple[str, object]] = [
        ("--first", first),
        ("--second", second),
        ("--month", month),
        ("--answers-dir", places.answers),
        ("--data-dir", places.data or "<시세 폴더>"),
        ("--journal-dir", places.journal),
        ("--settings", places.settings),
        ("--allocation-dir", places.allocations),
        ("--targets-dir", places.targets),
        ("--trial-count", count),
        ("--roll-start", roll[0]),
        ("--retrain-days", roll[1]),
        ("--market-holidays", places.holidays or "<휴장일 파일>"),
    ]
    if places.models is not None:
        given.append(("--models-dir", places.models))
    given += [(name, folder) for name, folder in zip(("--first-policy", "--second-policy"), policies, strict=True) if folder]
    if is_full:
        given.append(("--confirmation-dir", places.ledgers["prediction_confirmations"] or "<1층 확인 장부 폴더>"))
        given.append(("--holdout-dir", places.ledgers["locked_tests"] or "<홀드아웃 장부 폴더>"))
    words = ["python", "-m", "roboframework.experiments", "compare-returns"]
    return shlex.join(words + [str(item) for pair in given for item in pair])


def _qualification(found: Any) -> Qualification:
    certain = [item for item in found.shortfalls if item.reason != "unknown"]
    return Qualification(
        is_qualified=found.is_qualified,
        reasons=tuple(f"{item.layer}:{item.reason}" for item in certain),
        unknown=tuple(f"{item.layer}:{item.source}" for item in found.shortfalls if item.reason == "unknown"),
    )


def _folder(environ: Mapping[str, str], name: str) -> Path | None:
    value = environ.get(name, "").strip()
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    return path


def _shown(environ: Mapping[str, str], name: str) -> Path | None:
    """명령의 글에만 쓰는 자리. 상대 경로면 지금 폴더에서 본 절대 경로로 적는다."""
    value = environ.get(name, "").strip()
    return Path(value).absolute() if value else None
