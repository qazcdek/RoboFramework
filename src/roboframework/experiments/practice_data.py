"""실전 연습에 쓸 시세 사본, 지어낸 실험 기록, 목표 파일을 연습의 뿌리 안에 만든다. 뿌리 밖에는 쓰지 않는다.

`python -m roboframework.experiments.practice_data <명령>`으로 부른다. 진짜 실험의 명령과 섞이지 않게 따로 둔다.

@doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields, replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

from roboframework.allocation import RateCostModel
from roboframework.backtest import (
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutLedger,
    HoldoutSplit,
    MissingMarketDataError,
    PerformanceMetrics,
    ResearchSettings,
    StoredDailyMarketData,
    stored_trading_days,
)
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import Experiment
from roboframework.storage import StorageError

from .acceptance import CRITERIA
from .allocation import AllocationSetting, AllocationTrial
from .candidates import Bundle, CandidateSources, Eligibility, judge_bundles, read_bundle
from .confirmation import ConfirmationAttempt, ConfirmationLedger, PortfolioConfirmationAttempt
from .confirmation_run import confirmation_candidate
from .full_history import FullHistory, require_eligible
from .journal import ExperimentJournal, Proposal
from .live_pointer import LivePointer, LivePrediction, LiveRule, PointerKind, read_live_pointer
from .portfolio_choice import PortfolioChoice
from .targets import (
    ACCOUNTS,
    ChosenPolicy,
    TargetsBook,
    TargetsRefused,
    _cash_document,
    _document,
    _instrument,
    _plain,
    _rule_setting,
    check_adjusted_coverage,
    choose_attempt,
    choose_live,
)
from .trading_days import CalendarUnknown, MarketHolidays, read_market_holidays

# 이 도구가 만든 뿌리의 표시. 이것이 있는 뿌리의 기록만 고친다.
# @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
MARKER_FILE = "practice-data.json"
# 종목 하나의 비중과 종목의 수. 300만 원이면 한 종목에 48만 원이라 가장 비싼 종목도 네 주를 산다.
# @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
STOCK_WEIGHT = Decimal("0.16")
# @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
STOCK_COUNT = 5
# @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
MAX_PRICE = Decimal(100_000)

_KR = Market.KR
_PRACTICE = "practice"
_WINDOW = 20
# create가 뿌리에 옮겨 놓는 폴더.
_MADE = ("data", "experiments", "targets")
# 창 20거래일은 긴 연휴가 들어도 달력 60일 안이다.
_LOOKBACK = timedelta(days=60)
_FIRST_DAY = date(2020, 1, 2)
_MASTER_NAME = re.compile(r"[A-Za-z0-9_]+\.mst\.(?:zip|json)")
_ATTEMPT_FOLDER = re.compile(r"\d{6,}")
_QUARTER_FOLDER = re.compile(r"\d{4}-?Q[1-4]")
# 실험 폴더 안에서 기록과 장부를 두는 폴더의 이름.
_RECORD_FOLDERS = ("journal", "allocations", "screenings", "holdout", "confirmations", "portfolio_confirmations")
_LEDGER_FILE = re.compile(r"[0-9a-f]{64}\.json")
_PORTFOLIO = "low_volatility"
_TEMPORARY = ".practice-data.tmp"
_LEDGER_FORMATS = (ConfirmationAttempt.format_name, PortfolioConfirmationAttempt.format_name)
_LIVE = "live"


@dataclass(frozen=True, slots=True)
class PracticeRoot:
    """연습의 뿌리와 그 안의 자리.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """

    path: Path

    @property
    def data(self) -> Path:
        """시세의 사본(ROBOFRAMEWORK_DATA_DIR)."""
        return self.path / "data"

    @property
    def holidays(self) -> Path:
        """휴장일 파일."""
        return self.path / "holidays.json"

    @property
    def experiments(self) -> Path:
        """지어낸 실험 기록들과 연구 설정이 든 폴더."""
        return self.path / "experiments"

    @property
    def settings(self) -> Path:
        """지어낸 연구 설정 파일."""
        return self.experiments / "settings.json"

    @property
    def sources(self) -> CandidateSources:
        """자격을 볼 기록들."""
        folder = self.experiments
        return CandidateSources(
            journal=folder / "journal", allocations=folder / "allocations", targets=self.targets(None),
            policy_tests=folder / "policy_tests", settings=self.settings, prediction_confirmations=folder / "confirmations",
            portfolio_confirmations=folder / "portfolio_confirmations", locked_tests=folder / "holdout", allocation_trial=1,
        )  # fmt: skip

    def targets(self, account: str | None) -> Path:
        """그 계좌의 목표 폴더. 두 계좌의 목표는 한 폴더에 두지 않는다."""
        return self.path / ("live-targets" if account == _LIVE else "targets")

    @property
    def environment(self) -> dict[str, str]:
        """자격을 읽는 쪽에 줄 환경 변수."""
        found = self.sources
        return {
            "ROBOFRAMEWORK_DATA_DIR": str(self.data),
            "ROBOFRAMEWORK_JOURNAL_DIR": str(found.journal),
            "ROBOFRAMEWORK_ALLOCATION_DIR": str(found.allocations),
            "ROBOFRAMEWORK_CONFIRMATION_DIR": str(found.prediction_confirmations),
            "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR": str(found.portfolio_confirmations),
            "ROBOFRAMEWORK_HOLDOUT_DIR": str(found.locked_tests),
        }


def open_root(path: str | os.PathLike[str], *, is_made: bool) -> PracticeRoot:
    """뿌리로 쓸 수 있는 폴더인지 본다. 진짜 실험이나 시세의 폴더 안이거나, 뿌리 안에 링크나 하드 링크가 있으면 ValueError.

    is_made면 이 도구가 만든 것이어야 한다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    place = Path(path)
    if not place.is_absolute() or not place.is_dir() or place.resolve() != place:
        raise ValueError(f"the practice root {place} must be an existing folder, given by its absolute path without links")
    # 만든 뿌리는 표시로 알아본다. 그 안의 연습 기록을 진짜 것으로 잘못 보지 않게 위쪽만 본다.
    for folder in place.parents if is_made else (place, *place.parents):
        if why := _real_folder(folder):
            raise ValueError(f"the practice root {place} is inside {folder}, which holds {why}; use another folder")
    root = PracticeRoot(place)
    if is_made and not os.path.lexists(place / MARKER_FILE):
        raise ValueError(f"{place} was not made by this tool: it has no {MARKER_FILE}")
    _require_no_links(place)
    if is_made:
        _read_marker(root)
    return root


def _require_no_links(root: Path) -> None:
    """뿌리 안의 링크와 하드 링크를 거절한다. 그것을 따라 쓰면 뿌리 밖의 파일이 바뀐다."""

    def stop(error: OSError) -> None:
        raise ValueError(f"cannot look through the practice root: {error}") from None

    for folder, folders, files in os.walk(root, onerror=stop):
        for name in (*folders, *files):
            path = Path(folder, name)
            found = path.lstat()
            if stat.S_ISLNK(found.st_mode):
                raise ValueError(f"{path} is a link; the practice root must hold no links")
            if not stat.S_ISDIR(found.st_mode) and found.st_nlink > 1:
                raise ValueError(f"{path} has another name (a hard link); the practice root must hold no links")


def _names(folder: str | os.PathLike[str]) -> list[str]:
    """바로 아래의 이름들. 폴더가 아니거나 볼 수 없으면 비었다."""
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


def _real_folder(folder: Path) -> str | None:
    """시세나, 시도 기록 또는 장부가 바로 들거나 정한 이름의 폴더에 든 폴더면 무엇이 들었는지.

    folder 자신은 이름과 상관없이 모양으로 본다. 다른 이름의 이웃 폴더는 열지 않는다.
    """
    if os.path.lexists(folder / "marketdata"):
        return "market data"
    for place in (folder, *(folder / name for name in _RECORD_FOLDERS)):
        if _holds_records(place):
            return f"experiment records ({place})"
    return None


def _holds_records(folder: Path) -> bool:
    """시도 기록, 홀드아웃 장부, 확인 장부 가운데 하나의 모양인지. 볼 권한이 없는 것은 건너뛴다."""
    for name in _names(folder):
        if _ATTEMPT_FOLDER.fullmatch(name) and os.path.exists(folder / name / "proposal.json"):
            return True
        if _QUARTER_FOLDER.fullmatch(name) and any(map(_LEDGER_FILE.fullmatch, _names(folder / name))):
            return True
        if _LEDGER_FILE.fullmatch(name) and os.path.isfile(folder / name):
            try:
                document = json.loads((folder / name).read_text(encoding="utf-8"))
            except (OSError, RecursionError, ValueError):
                continue
            if isinstance(document, dict) and document.get("format") in _LEDGER_FORMATS:
                return True
    return False


def _read_marker(root: PracticeRoot) -> dict[str, object]:
    try:
        document = json.loads((root.path / MARKER_FILE).read_text(encoding="utf-8"))
        if document["format"] != "roboframework.practice-data" or document["format_version"] != 1:
            raise ValueError("unknown format")
    except (LookupError, OSError, TypeError, ValueError) as error:
        raise ValueError(f"{root.path} was not made by this tool: {error!r}") from None
    return document


def order_days(calendar: MarketHolidays, start: date, end: date, *, whole_month: bool) -> list[date]:
    """start부터 end까지의 거래일. whole_month면 start가 든 달의 첫 거래일부터다. 없으면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    first = start.replace(day=1) if whole_month else start
    days = [first + timedelta(days=step) for step in range((end - first).days + 1)]
    days = [day for day in days if calendar.is_trading_day(day)]
    if not days or end < start:
        raise ValueError(f"no trading day from {start} to {end}")
    return days


def create(
    root: str | os.PathLike[str], source: str | os.PathLike[str], start: date, end: date, holidays: str | os.PathLike[str]
) -> dict[str, object]:
    """빈 자리에 시세 사본, 지어낸 기록, 모의의 목표를 모두 만든다. 거절하거나 멈추게 하면 만든 것을 치운다.

    프로세스가 죽으면 남을 수 있고, 그때 다시 부르면 무엇을 지울지 말한다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    place = open_root(root, is_made=False)
    origin = Path(source).resolve()
    if origin == place.path or place.path in origin.parents:
        raise ValueError(f"the market data {origin} is inside the practice root")
    calendar = read_market_holidays(holidays)
    days = order_days(calendar, start, end, whole_month=True)
    _require_empty(place)
    content = Path(holidays).read_bytes()
    has_holidays = os.path.lexists(place.holidays)
    if has_holidays and place.holidays.read_bytes() != content:
        raise ValueError(f"{place.holidays} is another market holidays file")
    temporary = PracticeRoot(place.path / _TEMPORARY)
    temporary.path.mkdir()
    moved: list[str] = []
    try:
        copied = _copy_data(origin, temporary.data, calendar, days)
        _make_records(temporary, days[0])
        write_targets(temporary, calendar, days, account="paper")
        temporary.holidays.write_bytes(content)
        marker = {
            "format": "roboframework.practice-data", "format_version": 1,
            "note": "연습의 자료다. 여기의 실험 기록은 지어낸 것이라 진짜 기록, 순위, 후보에 넣지 않는다.",
            "start": days[0].isoformat(), "end": days[-1].isoformat(), "copied": copied,
        }  # fmt: skip
        text = json.dumps(marker, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        (temporary.path / MARKER_FILE).write_text(text, encoding="utf-8")
        # 표시가 마지막이다. 옮기다 멈춘 뿌리는 이 도구가 만든 것으로 보지 않는다.
        for name in (*_MADE, *(() if has_holidays else ("holidays.json",)), MARKER_FILE):
            os.replace(temporary.path / name, place.path / name)
            moved.append(name)
    except BaseException:
        for name in moved:
            os.replace(place.path / name, temporary.path / name)
        raise
    finally:
        shutil.rmtree(temporary.path)
    return {
        "days": [day.isoformat() for day in days], "copied_files": len(copied),
        "master_days": sorted({Path(name).parent.name for name in copied if "/master_file/" in name}),
        "environment": place.environment, "holidays": str(place.holidays), "targets": str(place.targets(None)),
        "settings": str(place.settings),
    }  # fmt: skip


def _require_empty(root: PracticeRoot) -> None:
    """만들 자리가 비었는지 본다. 앞서 죽은 create가 남긴 것이면 무엇을 지울지 말한다."""
    if os.path.lexists(root.path / MARKER_FILE):
        raise ValueError(f"{root.path} is already made; add days with the targets command or use an empty root")
    left = [str(root.path / name) for name in (_TEMPORARY, *_MADE) if os.path.lexists(root.path / name)]
    if left:
        raise ValueError(
            f"{', '.join(left)} is already there without {MARKER_FILE}: an earlier create was cut off, or it is not "
            f"from this tool; make sure no create is running, delete it if it is a leftover, and run create again"
        )


# 시세


def _copy_data(origin: Path, target: Path, calendar: MarketHolidays, days: Sequence[date]) -> dict[str, str]:
    """이름을 정한 파일만 베끼고, 파일마다의 SHA-256을 준다. 있어야 할 날이 원주가에 없으면 ValueError."""
    needed = set(order_days(calendar, calendar.previous_trading_day(days[0]), days[-1], whole_month=False))
    found = {
        name: _copy_file(origin, target, name) for name in _data_names(origin / "marketdata", days[0], days[-1])
    }
    missing = sorted(needed - set(stored_trading_days(target, start=max(_FIRST_DAY, min(needed)), end=days[-1])))
    if missing:
        raise ValueError(f"no raw prices are stored on {', '.join(map(str, missing[:5]))} ({len(missing)} days)")
    return found


def _data_names(folder: Path, start: date, end: date) -> list[str]:
    """베낄 파일. 여기 없는 것은 원본에 있어도 옮기지 않는다."""
    years = range(start.year - 1, end.year + 1)
    market = _KR.value
    prices = ("daily_raw", "daily_adjusted")
    names = [f"index_daily/{market}/{name}.parquet" for name in ("KOSPI", "CD91")] + [f"security_group/{market}/groups.json"]
    names += [f"{kind}/{market}/{year}.parquet" for kind in prices for year in range(start.year, end.year + 1)]
    for name in names:
        if not os.path.lexists(folder / name):
            raise ValueError(f"the market data has no {name}")
    optional = [f"{kind}/{market}/{start.year - 1}.parquet" for kind in prices]
    optional += [f"daily_raw/{market}/provisional.json", f"daily_adjusted/{market}/state.json"]
    optional += [f"index_daily/{market}/KOSPI200.parquet"]
    names += [name for name in optional if os.path.lexists(folder / name)]
    master = {}
    for year in years:
        for place in (folder / "master_file" / market / str(year)).glob("????-??-??"):
            try:
                day = date.fromisoformat(place.name)
            except ValueError:
                continue
            if day <= end:
                master[day] = place
    # 첫날에 볼 수 있는 가장 새 것과 그 뒤의 것.
    first = max((day for day in master if day <= start), default=start)
    for day, place in sorted(master.items()):
        if day >= first:
            files = sorted(item for item in place.iterdir() if _MASTER_NAME.fullmatch(item.name))
            names += [str(item.relative_to(folder)) for item in files]
    return [f"marketdata/{name}" for name in names]


def _copy_file(origin: Path, target: Path, name: str) -> str:
    """바이트를 읽어 새 파일로 쓴다. 원본은 읽기로만 열고, 원본 폴더 아래의 어디든 링크거나 보통 파일이 아니면 ValueError."""
    path = target / name
    path.parent.mkdir(parents=True, exist_ok=True)
    *folders, last = Path(name).parts
    parent = os.open(origin, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # 폴더를 하나씩 열어, 중간의 폴더가 링크여도 따라가지 않는다.
        for folder in folders:
            inner = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = inner
        descriptor = os.open(last, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    except OSError as error:
        raise ValueError(f"cannot copy {name}: it or a folder above it is a link or cannot be opened: {error}") from None
    finally:
        os.close(parent)
    digest = hashlib.sha256()
    with os.fdopen(descriptor, "rb") as reader:
        if not stat.S_ISREG(os.fstat(reader.fileno()).st_mode):
            raise ValueError(f"cannot copy {name}: it is not a regular file")
        with path.open("xb") as writer:
            while block := reader.read(1 << 20):
                digest.update(block)
                writer.write(block)
    return digest.hexdigest()


# 지어낸 기록


def _records_moment(first_day: date) -> datetime:
    """기록을 적은 것으로 할 때. 두 분기 앞이라, 뒤에 자격을 잃게 하는 기록과 같은 분기가 되지 않는다."""
    quarter = date(first_day.year, (first_day.month - 1) // 3 * 3 + 1, 1)
    return datetime.combine(quarter - timedelta(days=100), time(0), tzinfo=UTC)


def _roll_start(first_day: date) -> date:
    return _records_moment(first_day).date()


def _split(first_day: date) -> HoldoutSplit:
    end = _roll_start(first_day) - timedelta(days=30)
    return HoldoutSplit(
        open_start=end - timedelta(days=900), open_end=end - timedelta(days=300), holdout_start=end - timedelta(days=90),
        holdout_end=end, gap_days=140,
    )  # fmt: skip


def _make_records(root: PracticeRoot, first_day: date) -> None:
    """합격한 1층의 실험, equal_weight의 운용 시도, 확인과 잠근 시험의 장부를 짓고 읽는 쪽의 함수로 확인한다."""
    for name in ("journal", "allocations", "confirmations", "portfolio_confirmations", "holdout"):
        (root.experiments / name).mkdir(parents=True)
    zero = Decimal(0)
    settings = ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
        initial_cash=Decimal(3_000_000), calibrated_architectures=(),
    )  # fmt: skip
    root.settings.write_text(settings.to_json(), encoding="utf-8")
    experiment = Experiment(
        training_days=60, validation_days=60, universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
        features=(PartChoice("trading_value", {"days": 5}),), target=PartChoice("forward_return", {"horizon_days": 5}),
        architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
    )  # fmt: skip
    moment = _records_moment(first_day)
    split = _split(first_day)
    reason = "연습에 쓰려고 지어낸 기록. 진짜 실험이 아니다"
    journal, allocations = _journals(root)
    number = journal.begin(Proposal(experiment=experiment, reason=reason, proposed_by=_PRACTICE), settings, moment)
    empty = {"comparison": None, "whole": None, "folds": [], _PRACTICE: True}
    result = empty | {"split": {"holdout_end": split.holdout_end.isoformat()}}
    journal.finish(number, finished_at=moment, seconds=0.0, result=result)
    trial = AllocationTrial(number=number, experiment_id=experiment.id, setting=_setting())
    number = allocations.begin(Proposal(experiment=trial, reason=reason, proposed_by=_PRACTICE), settings, moment)
    allocations.finish(number, finished_at=moment, seconds=0.0, result=empty | {"allocation": {"folds": []}})
    candidate = confirmation_candidate([experiment.id])
    ledger = ConfirmationLedger(root.experiments / "confirmations")
    confirmed = ConfirmationAttempt(
        candidate_id=candidate, settings_id=settings.id, criteria_version=CRITERIA.version, model_sha256="0" * 64,
        early_data=None, delisted_sha256=None, started_at=moment,
    )  # fmt: skip
    ledger.begin(confirmed)
    gates = {
        _PRACTICE: True, "confirmation": {"passed": True, "failures": []}, "stress": {"passed": True}, "held": False,
        "failed_conditions": [],
    }  # fmt: skip
    ledger.finish(replace(confirmed, passed=True, gates=gates))
    _add_locked_test(root, candidate, split, moment, failed=())
    pointer = LivePointer(
        changed_at=moment,
        prediction=LivePrediction(
            attempt=1, experiment_id=experiment.id, settings_id=settings.id, roll_start=_roll_start(first_day),
            full_history=True,
        ),
        rule=LiveRule(allocation_trial=1, setting_id=_setting().id),
    )  # fmt: skip
    # 실전의 가리키는 파일을 쓰는 쪽이 보는 것과 같은 검사다.
    chosen, _ = choose_live(root.path, pointer, first_day, journal=journal, allocations=allocations, settings=settings)
    require_eligible(_full_history(root), chosen.experiment, settings)


def _add_locked_test(
    root: PracticeRoot, candidate: str, split: HoldoutSplit, moment: datetime, *, failed: Sequence[str]
) -> None:
    made = HoldoutAttempt(
        experiment_id=candidate, model_name=_PRACTICE, model_version="1", split=split, started_at=moment
    )
    ledger = HoldoutLedger(root.experiments / "holdout", limit=3)
    ledger.begin(made)
    measures = {
        _PRACTICE: True, "layer": 1, "criteria_version": CRITERIA.version, "failed_conditions": list(failed),
        "cost": {"passed": not failed}, "replacement": {"passed": not failed, "failed_conditions": []},
        "judged_on": moment.astimezone(_KR.timezone).date().isoformat(),
    }  # fmt: skip
    metrics = PerformanceMetrics(**dict.fromkeys((item.name for item in fields(PerformanceMetrics)), 0.0))
    ledger.finish(replace(made, passed=not failed, metrics=metrics, measures=measures))


def _setting() -> AllocationSetting:
    return AllocationSetting(rule="equal_weight", portfolios={_PORTFOLIO: PortfolioChoice(strategy=_PORTFOLIO)})


def _journals(root: PracticeRoot) -> tuple[ExperimentJournal, ExperimentJournal]:
    return ExperimentJournal(root.experiments / "journal"), ExperimentJournal(root.experiments / "allocations")


def _full_history(root: PracticeRoot) -> FullHistory:
    def load(_: date) -> StoredDailyMarketData:
        raise ValueError("the practice does not learn")

    return FullHistory(
        load_data=load, first_day=_FIRST_DAY, confirmation_directory=root.experiments / "confirmations",
        holdout_directory=root.experiments / "holdout",
    )  # fmt: skip


def lose_eligibility(root: str | os.PathLike[str], day: date) -> dict[date, Eligibility]:
    """day의 주문부터 묶음이 자격을 잃게, 앞날에 떨어진 잠근 시험 하나를 더한다. 앞날까지의 자격은 그대로다.

    장부가 한 분기에 하나만 받으므로 앞날이 든 분기에 이미 불렀으면 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    place = open_root(root, is_made=True)
    before = day - timedelta(days=1)
    first_day = date.fromisoformat(str(_read_marker(place)["start"]))
    if day <= first_day:
        raise ValueError(f"the day must be after the first day {first_day}")
    journal, _ = _journals(place)
    experiment_id = journal.read(1).experiment_id
    moment = datetime.combine(before, time(9), tzinfo=_KR.timezone).astimezone(UTC)
    try:
        _add_locked_test(place, confirmation_candidate([experiment_id]), _split(first_day), moment, failed=("sharpe",))
    except HoldoutAlreadyUsedError as error:
        raise ValueError(f"the eligibility was already lost in this quarter; lose works once a quarter: {error}") from None
    bundle = _bundle(place)
    found = judge_bundles(place.sources, {before: bundle, day: bundle})
    if found[day].is_qualified is not False:
        raise ValueError(f"the bundle is still qualified on {day}")
    return found


def _bundle(root: PracticeRoot) -> Bundle:
    """기록의 묶음. 목표 파일의 모양으로 만든 뒤 진짜 함수로 읽는다."""
    day = date(2026, 1, 2)
    return read_bundle(_rule_document(root, day, day, [], None))


# 목표


def choose_stocks(data: StoredDailyMarketData, close_day: date) -> list[Instrument]:
    """20거래일을 쉬지 않고 거래된 10만 원까지의 종목 가운데 거래대금이 큰 다섯. 모자라면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    days = [day for day in data.trading_days() if day <= close_day][-_WINDOW:]
    if len(days) < _WINDOW or days[-1] != close_day:
        raise ValueError(f"the {_WINDOW} trading days up to {close_day} are not all stored")
    check_adjusted_coverage(data, close_day)
    values: dict[Instrument, Decimal] = {}
    for place, day in enumerate(days):
        quotes = data.quotes(day)
        traded = {}
        for item, quote in quotes.items():
            if quote.bar is not None and item.asset_class is AssetClass.STOCK and (place == 0 or item in values):
                traded[item] = values.get(item, Decimal(0)) + quote.bar.close * quote.bar.volume
        # 하루라도 거래가 없던 종목은 빠진다. 거래 정지 종목이 여기서 걸러진다.
        values = traded
    last = data.quotes(close_day)
    found = [item for item in values if last[item].bar.close <= MAX_PRICE]  # type: ignore[union-attr]
    if len(found) < STOCK_COUNT:
        raise ValueError(f"only {len(found)} stocks can be bought on {close_day}, fewer than {STOCK_COUNT}")
    return sorted(found, key=lambda item: (-values[item], item.symbol))[:STOCK_COUNT]


def write_targets(
    root: PracticeRoot,
    calendar: MarketHolidays,
    days: Sequence[date],
    *,
    account: str,
    pointer: LivePointer | None = None,
) -> list[Path]:
    """날마다의 목표를 만들어 자격을 확인하고 쓴다. 있던 날의 파일은 내용이 같아야 한다. 틀리면 하나도 쓰지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    if account not in ACCOUNTS:
        raise ValueError(f"the account must be one of {', '.join(ACCOUNTS)}, got {account!r}")
    if pointer is not None and account != _LIVE:
        raise ValueError("only the targets of the live account follow the live pointer")
    settings = ResearchSettings.from_json(root.settings.read_text(encoding="utf-8"))
    is_cash = pointer is not None and pointer.kind is PointerKind.CASH
    if pointer is not None and not is_cash:
        if pointer.kind is not PointerKind.RULE:
            raise ValueError("the practice has no learned policy; point to the rule or to cash")
        journal, allocations = _journals(root)
        choose_live(root.path, pointer, days[0], journal=journal, allocations=allocations, settings=settings)
    closes = {day: calendar.previous_trading_day(day) for day in days}
    data = None
    if not is_cash:
        start = max(_FIRST_DAY, closes[days[0]] - _LOOKBACK)
        data = StoredDailyMarketData(root.data, start=start, end=closes[days[-1]])
    documents = {}
    for day, close_day in closes.items():
        if data is None:
            document = _cash_document(day, close_day, settings, _made_at(day))
        else:
            document = _rule_document(root, day, close_day, choose_stocks(data, close_day), pointer)
        documents[day] = document | {"account": account}
        if pointer is not None:
            documents[day]["pointer"] = pointer.to_document()
    if not is_cash and (pointer is None or pointer.prediction.full_history):  # type: ignore[union-attr]
        judged = judge_bundles(root.sources, {day: read_bundle(document) for day, document in documents.items()})
        lost = [day for day, item in judged.items() if item.is_qualified is None]
        if lost:
            raise ValueError(f"the records cannot tell whether the bundle is qualified on {lost[0]}")
    book = TargetsBook(root.targets(account))
    new = []
    for day, document in documents.items():
        if os.path.lexists(book.path(day)):
            if book.read(day) != document:
                raise ValueError(f"{book.path(day)} is already there with other targets")
        else:
            new.append(day)
    for day in new:
        book.write(day, documents[day])
    return [book.path(day) for day in new]


def _made_at(day: date) -> datetime:
    return datetime.combine(day, time(7, 30), tzinfo=_KR.timezone)


def _rule_document(
    root: PracticeRoot, day: date, close_day: date, stocks: Sequence[Instrument], pointer: LivePointer | None
) -> dict[str, object]:
    """목표 서비스가 규칙(equal_weight)으로 내는 것과 같은 칸의 내용."""
    journal, _ = _journals(root)
    settings = ResearchSettings.from_json(root.settings.read_text(encoding="utf-8"))
    chosen = choose_attempt(journal, settings, day, 1)
    if pointer is not None:
        chosen = replace(chosen, chosen_by="policy")
    policy = ChosenPolicy(trial=1, setting=_setting())
    ordered = sorted(stocks, key=lambda item: item.symbol)
    weights = {
        "weights": [{**_instrument(item), "weight": _plain(STOCK_WEIGHT)} for item in ordered],
        "cash": _plain(1 - STOCK_WEIGHT * len(stocks)),
    }
    is_full = pointer is None or (pointer.prediction is not None and pointer.prediction.full_history)
    if pointer is not None and pointer.prediction is not None:
        roll_start = pointer.prediction.roll_start
    else:
        holdout_end = date.fromisoformat(chosen.attempt.result["split"]["holdout_end"])  # type: ignore[index]
        roll_start = holdout_end + timedelta(days=30)
    parts: dict[str, object] = {
        "close_day": close_day.isoformat(),
        "target": weights,
        "tranches": [{"portfolio": _PORTFOLIO, "choice_day": close_day.isoformat(), "chooses_today": True, **weights}],
        "predictions": {"prediction_name": _PRACTICE, "days": {}},
        "allocation": {
            "trial": 1, "rule": policy.setting.rule, "fold": None, "fingerprint": None, "learned_on": None,
            "rule_setting": _rule_setting(policy), "choices": policy.setting.choices(), "roll_start": roll_start.isoformat(),
            "first_decision_day": roll_start.isoformat(), "retrain_days": 63, "rebalances_today": True,
            "last_rebalance_day": close_day.isoformat(), "weights": {_PORTFOLIO: "1"}, "cash": "0",
            "policy_weights": {_PORTFOLIO: "1"}, "policy_cash": "0", "settings": {_PORTFOLIO: {}}, "backtest_trades": False,
            "trial_count": 1, "missing_inputs": [],
        },
    }  # fmt: skip
    if is_full:
        parts["full_history"] = {
            "used": "full", "first_day": _FIRST_DAY.isoformat(), "early_data": None, "compared_days": 0, "checks": [],
            "tested": None, "problem": None,
        }  # fmt: skip
    return _document(day, chosen, settings, parts, _made_at(day))


def add_targets(
    root: str | os.PathLike[str],
    start: date,
    end: date,
    *,
    account: str,
    live_pointer: str | os.PathLike[str] | None = None,
) -> list[Path]:
    """만든 뿌리에 목표를 더한다. 모의는 start가 든 달의 첫 거래일부터, 실전은 start부터 end까지다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    place = open_root(root, is_made=True)
    first_day = date.fromisoformat(str(_read_marker(place)["start"]))
    pointer = None
    if live_pointer is not None:
        if place.path not in Path(live_pointer).resolve().parents:
            raise ValueError(f"the live pointer {live_pointer} is outside the practice root")
        pointer = read_live_pointer(live_pointer)
    calendar = read_market_holidays(place.holidays)
    days = order_days(calendar, start, end, whole_month=account != _LIVE)
    if days[0] < first_day:
        raise ValueError(f"the records of this root begin on {first_day}")
    return write_targets(place, calendar, days, account=account, pointer=pointer)


def check(root: str | os.PathLike[str]) -> dict[str, dict[str, object]]:
    """뿌리에 있는 목표의 날마다 묶음의 자격과 모자란 까닭.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    place = open_root(root, is_made=True)
    found = {}
    for account in ACCOUNTS:
        book = TargetsBook(place.targets(account))
        days = [date.fromisoformat(path.stem) for path in book._files()]
        documents = {day: book.read(day) for day in days}
        bundles = {day: read_bundle(item) for day, item in documents.items()}  # type: ignore[arg-type]
        judged = judge_bundles(place.sources, bundles)
        found[account] = {
            day.isoformat(): {"is_qualified": item.is_qualified, "reasons": [part.reason for part in item.shortfalls]}
            for day, item in sorted(judged.items())
        }
    return found


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m roboframework.experiments.practice_data", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)

    def add(name: str, text: str) -> Callable[..., object]:
        command = commands.add_parser(name, help=text)
        command.add_argument("--root", required=True, type=Path, help="the practice root (an existing folder, absolute)")
        return command.add_argument

    argument = add("create", "copy the market data and make the records and the paper targets")
    argument("--data-dir", required=True, type=Path, help="the stored market data (read only)")
    argument("--market-holidays", required=True, type=Path)
    argument("--start", required=True, type=date.fromisoformat)
    argument("--end", required=True, type=date.fromisoformat)
    argument = add("targets", "add the targets of more days or of the live account")
    argument("--start", required=True, type=date.fromisoformat)
    argument("--end", required=True, type=date.fromisoformat)
    argument("--account", choices=ACCOUNTS, default="paper")
    argument("--live-pointer", type=Path, help="the folder of the live pointer inside the root")
    argument = add("lose", "make the bundle lose its eligibility from one order day on")
    argument("--day", required=True, type=date.fromisoformat)
    add("check", "show whether the bundle of each day is qualified")
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """명령을 실행한다. 되면 0, 거절하면 2다.

    @doc: knowledge/semantic/design/Experiments.md#510-실전-연습의-자료
    """
    options = _parse(arguments)
    try:
        if options.command == "create":
            found: object = create(options.root, options.data_dir, options.start, options.end, options.market_holidays)
        elif options.command == "targets":
            made = add_targets(
                options.root, options.start, options.end, account=options.account, live_pointer=options.live_pointer
            )
            found = {"written": [str(path) for path in made]}
        elif options.command == "lose":
            judged = lose_eligibility(options.root, options.day)
            found = {day.isoformat(): item.is_qualified for day, item in judged.items()}
        else:
            found = check(options.root)
    except (CalendarUnknown, MissingMarketDataError, OSError, StorageError, TargetsRefused, ValueError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(json.dumps(found, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
