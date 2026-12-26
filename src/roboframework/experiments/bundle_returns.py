"""두 묶음(또는 두 정책)을 같은 날, 같은 체결·비용으로 굴려 순수익을 견주고 답을 한 번만 남긴다.

답은 실제 돈의 자격에 닿으므로 roboframework.agents에서 부르지 않고 에이전트의 폴더, 주간 요약, LLM에 넘기지 않는다.

@doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
"""

import enum
import hashlib
import json
import math
import os
import statistics
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from functools import partial
from pathlib import Path
from typing import Any

from roboframework.backtest import DailyMarketData, MissingMarketDataError, PastMarketData, ResearchSettings, TrainingHistory
from roboframework.market import require_aware
from roboframework.models import experiment_from_json, experiment_to_json, load_experiment_model
from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE
from roboframework.storage.files import StorageError, write_atomically, write_lock

# 새 프로세스를 띄우는 함수를 시험이 targets에서 바꿔 넣으므로 모듈로 부른다.
from . import targets
from .allocation import AllocationSetting
from .candidates import Bundle, _bundle_portfolios
from .full_history import FULL_HISTORY_FIRST_DAY, FullHistory, require_eligible
from .journal import ExperimentJournal
from .live_allocation import (
    DEFAULT_RETRAIN_DAYS,
    DEFAULT_ROLL_START,
    InputsUnavailable,
    PolicyUnusable,
    allocation_parts,
    load_policy,
    policy_fingerprint,
)
from .policy_test import DEPLOY_FILE, PolicyTestRequest
from .portfolio_choice import choice_from_resolved
from .targets import _SIMPLE_RULE, ChosenPolicy, TargetsRefused, choose_attempt, choose_policy
from .trading_days import CalendarUnknown, TradingCalendar

type ProvisionalDays = Callable[[date, date], Collection[date]]

_FORMAT = "roboframework.bundle-returns"
_FORMAT_VERSION = 1


class ComparisonRefusal(enum.StrEnum):
    """견주지 않은 까닭.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """

    UNKNOWN_BUNDLE = "unknown_bundle"
    LEARNED_DAYS = "learned_days"
    NOT_FINAL = "not_final"
    MISSING_DATA = "missing_data"
    FAILED = "failed"


class ComparisonRefused(Exception):
    """견줄 수 없다. 어느 쪽이 큰지 모르는 것이다. 글에 수익을 싣지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """

    def __init__(self, reason: ComparisonRefusal, message: str) -> None:
        super().__init__(message)
        self.reason = reason

    def __reduce__(self) -> tuple[object, ...]:
        # 새 프로세스에서 부른 쪽으로 넘길 수 있게 한다.
        return (ComparisonRefused, (self.reason, str(self)))


@dataclass(frozen=True, slots=True, kw_only=True)
class ReturnSources:
    """묶음의 이름만으로 모르는 것: 기록, 연구 설정, 시세, 임시 날, 달력, 답의 폴더와 아침의 목표와 같은 굴리기의 값.

    load_data는 마지막 날을 받아 그날까지의 시세를 열고, provisional_days는 두 날 사이의 임시 원주가의 날을 준다. 둘은 새
    프로세스에 넘기므로 모듈의 함수여야 한다. apart는 답의 폴더와 떨어져 있어야 하는 폴더들(아침의 목표와 모델, 장부)이다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """

    journal: ExperimentJournal
    allocations: ExperimentJournal
    settings: ResearchSettings
    load_data: Callable[[date], DailyMarketData]
    provisional_days: ProvisionalDays
    calendar: TradingCalendar
    answers: str | os.PathLike[str]
    apart: Sequence[str | os.PathLike[str]] = ()
    roll_start: date = DEFAULT_ROLL_START
    retrain_days: int = DEFAULT_RETRAIN_DAYS
    full_history: FullHistory | None = None

    def __post_init__(self) -> None:
        answers = Path(self.answers).resolve()
        for folder in (self.journal.directory, self.allocations.directory, *self.apart):
            place = Path(folder).resolve()
            if answers.is_relative_to(place) or place.is_relative_to(answers):
                raise ValueError(f"the answers folder {answers} must be apart from {place}")


@dataclass(frozen=True, slots=True, kw_only=True)
class BundleReturns:
    """한쪽의 이름(identity)과, 견주는 첫날의 앞 거래일부터 날마다의 총자산.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """

    identity: Mapping[str, object]
    equities: tuple[Decimal, ...]

    @property
    def growth(self) -> Fraction:
        """마지막 날의 총자산 ÷ 첫날의 앞 거래일의 총자산(정확한 값)."""
        return Fraction(self.equities[-1]) / Fraction(self.equities[0])

    @property
    def net_return(self) -> float:
        """순수익의 비율."""
        return float(self.growth - 1)

    @property
    def daily(self) -> tuple[float, ...]:
        """날마다의 총자산의 변화 비율."""
        return tuple(
            float(Fraction(after) / Fraction(before) - 1)
            for before, after in zip(self.equities, self.equities[1:], strict=False)
        )

    def to_document(self) -> dict[str, object]:
        """JSON으로 적을 값."""
        return {
            "identity": dict(self.identity),
            "equities": [str(item) for item in self.equities],
            "daily": list(self.daily),
            "net_return": self.net_return,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class ReturnComparison:
    """두 묶음의 같은 날 순수익. first가 이전 것이고, 비기면 first다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """

    question: str
    days: tuple[date, ...]
    first: BundleReturns
    second: BundleReturns
    trial_count: int
    created_at: datetime

    @property
    def second_is_larger(self) -> bool:
        """second의 순수익이 더 크면 참. 비기면 거짓이다."""
        return self.second.growth > self.first.growth

    @property
    def luck_width(self) -> float | None:
        """우연의 폭: 하루 차이의 표준편차 × √(날 수). 날이 하나면 None."""
        differences = [two - one for one, two in zip(self.first.daily, self.second.daily, strict=True)]
        return None if len(differences) < 2 else statistics.stdev(differences) * math.sqrt(len(differences))

    def swapped(self) -> "ReturnComparison":
        """앞과 뒤를 바꾼 같은 물음의 답."""
        return replace(self, first=self.second, second=self.first)

    def to_document(self) -> dict[str, object]:
        """JSON으로 적을 값."""
        document: dict[str, object] = {
            "format": _FORMAT,
            "format_version": _FORMAT_VERSION,
            "question": self.question,
            "days": [day.isoformat() for day in self.days],
            "first": self.first.to_document(),
            "second": self.second.to_document(),
            "difference": float(self.second.growth - self.first.growth),
            "luck_width": self.luck_width,
            "second_is_larger": self.second_is_larger,
            "trial_count": self.trial_count,
            "created_at": self.created_at.isoformat(),
        }
        return document | {"sha256": _digest(document)}

    @classmethod
    def from_document(cls, document: Any) -> "ReturnComparison":
        """to_document의 값에서 되읽는다. 비율은 총자산에서 다시 셈한다. 형식이나 내용의 해시가 틀리면 ValueError."""
        try:
            if (document["format"], document["format_version"]) != (_FORMAT, _FORMAT_VERSION):
                raise ValueError("not a comparison of bundle returns")
            if document["sha256"] != _digest({name: value for name, value in document.items() if name != "sha256"}):
                raise ValueError("the content does not match its hash")
            days = tuple(date.fromisoformat(item) for item in document["days"])
            sides = [
                BundleReturns(
                    identity=dict(document[name]["identity"]),
                    equities=tuple(Decimal(item) for item in document[name]["equities"]),
                )
                for name in ("first", "second")
            ]
            if not days or any(
                len(side.equities) != len(days) + 1 or not all(item.is_finite() and item > 0 for item in side.equities)
                for side in sides
            ):
                raise ValueError("the equities do not match the days")
            return cls(
                question=str(document["question"]),
                days=days,
                first=sides[0],
                second=sides[1],
                trial_count=int(document["trial_count"]),
                created_at=require_aware(datetime.fromisoformat(document["created_at"]), "created_at"),
            )
        except (AttributeError, InvalidOperation, KeyError, TypeError) as error:
            raise ValueError(f"the comparison cannot be read: {error!r}") from error


@dataclass(frozen=True, slots=True, kw_only=True)
class _Side:
    """굴릴 수 있게 되돌린 묶음. 새 프로세스에 넘기므로 글과 바이트만 담는다."""

    experiment_id: str
    experiment: str
    is_full_history: bool
    setting: str
    files: Mapping[str, bytes] | None = field(repr=False)
    learned_to: date | None


def compare_bundles(
    sources: ReturnSources,
    first: Bundle,
    second: Bundle,
    month: date,
    *,
    used_from: date | None = None,
    first_policy: str | os.PathLike[str] | None = None,
    second_policy: str | os.PathLike[str] | None = None,
    trial_count: int | None = None,
    clock: Callable[[], datetime] | None = None,
) -> ReturnComparison:
    """두 묶음을 month가 든 달의 모든 거래일(used_from을 주면 그날부터)에 견준다. 셈할 수 없으면 ComparisonRefused.

    first_policy와 second_policy는 운용 시도의 정책 대신 쓸, 같은 설정을 다시 배운 정책의 폴더(deploy.json이 있는 곳)다.
    이미 답한 물음이면 시세를 열지 않고 그 답을 돌려준다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    if used_from is not None and (used_from.year, used_from.month) != (month.year, month.month):
        raise ValueError(f"used_from {used_from} is not in the month {month:%Y-%m}")
    rolled, before, days = _days(sources, month, used_from)
    asked = ((first, _trained_again(sources, first, first_policy)), (second, _trained_again(sources, second, second_policy)))
    named = [(_identity(sources, bundle, policy), bundle, policy) for bundle, policy in asked]
    wanted = named[0][0]
    # 두 쪽의 차례를 바꾼 것은 같은 물음이다.
    named.sort(key=lambda item: _canonical(item[0]))
    identities = [item[0] for item in named]
    question = _digest(
        {
            "format": _FORMAT,
            "sides": identities,
            "days": [days[0].isoformat(), days[-1].isoformat()],
            "settings_id": sources.settings.id,
            "roll_start": sources.roll_start.isoformat(),
            "retrain_days": sources.retrain_days,
        }
    )
    answers = Path(sources.answers)
    path = answers / f"{month:%Y-%m}" / f"{question[:16]}.json"
    # 기록을 열기 앞에 본다. 이미 낸 답은 묶음을 되돌리지 못해도 그대로 준다.
    found = _read(path, question, identities, days)
    if found is None:
        sides = [_side(sources, bundle, policy) for _, bundle, policy in named]
        for side in sides:
            if side.learned_to is not None and days[0] <= side.learned_to:
                raise ComparisonRefused(
                    ComparisonRefusal.LEARNED_DAYS,
                    f"the policy learned up to {side.learned_to}, so it cannot be compared from {days[0]}",
                )
        try:
            with write_lock(answers, 0):
                found = _read(path, question, identities, days)
                if found is None:
                    count = sources.journal.count() if trial_count is None else trial_count
                    models = answers / "models" / days[-1].isoformat()
                    equities = _run(sources, sides, rolled, (before, *days), count, models)
                    one, two = (
                        BundleReturns(identity=identity, equities=values)
                        for identity, values in zip(identities, equities, strict=True)
                    )
                    now = require_aware((clock or (lambda: datetime.now(UTC)))(), "clock")
                    found = ReturnComparison(
                        question=question, days=days, first=one, second=two, trial_count=count, created_at=now
                    )
                    text = json.dumps(found.to_document(), ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False)
                    write_atomically(path, lambda temporary: temporary.write_text(text + "\n", encoding="utf-8"))
        except (OSError, StorageError) as error:
            raise ComparisonRefused(ComparisonRefusal.FAILED, str(error)) from error
    return found if found.first.identity == wanted else found.swapped()


def _days(sources: ReturnSources, month: date, used_from: date | None) -> tuple[tuple[date, ...], date, tuple[date, ...]]:
    """굴리기의 첫날부터 달의 끝까지의 거래일, 견주는 첫날의 앞 거래일, 견주는 날들. 달력으로만 정한다."""
    start = date(month.year, month.month, 1)
    day = (start + timedelta(days=32)).replace(day=1)
    found: list[date] = []
    try:
        while (day := sources.calendar.previous_trading_day(day)) >= min(sources.roll_start, start):
            found.append(day)
    except CalendarUnknown as unknown:
        raise ComparisonRefused(ComparisonRefusal.MISSING_DATA, str(unknown)) from None
    found.reverse()
    days = tuple(day for day in found if day >= (used_from or start))
    earlier = [day for day in found if sources.roll_start <= day < days[0]] if days else []
    if not earlier:
        raise ComparisonRefused(
            ComparisonRefusal.MISSING_DATA,
            f"no trading day of {month:%Y-%m} can be compared after the roll starts on {sources.roll_start}",
        )
    return (*earlier, *days), earlier[-1], days


def _unknown(message: str) -> ComparisonRefused:
    return ComparisonRefused(ComparisonRefusal.UNKNOWN_BUNDLE, message)


def _identity(sources: ReturnSources, bundle: Bundle, policy: "_Policy | None") -> dict[str, object]:
    """묶음의 값만으로 정하는 한쪽의 이름. 기록이 뒤에 바뀌어도 같은 묶음은 같은 이름이다."""
    if bundle.attempt is None or bundle.experiment_id is None or bundle.trial is None:
        raise _unknown("a bundle without a first layer or an allocation attempt is not compared")
    if bundle.rule_setting is None or None in bundle.portfolios.values():
        raise _unknown("an old targets file does not say the portfolios or the rule of its bundle")
    first_day = FULL_HISTORY_FIRST_DAY if sources.full_history is None else sources.full_history.first_day
    learned: dict[str, object] | None = None
    if policy is not None:
        learned = {"fingerprint": policy_fingerprint(policy.files), "training_end": policy.learned_to.isoformat()}
    elif bundle.rule != _SIMPLE_RULE:
        # 시도의 정책은 바뀌지 않으므로 번호가 정책의 이름이다.
        learned = {"trial": bundle.trial}
    try:
        portfolios = sorted(_canonical(item.resolved) for item in bundle.portfolios.values())  # type: ignore[union-attr]
        return {
            "attempt": bundle.attempt,
            "experiment_id": bundle.experiment_id,
            "full_history_from": first_day.isoformat() if bundle.is_full_history else None,
            "portfolios": _digest(portfolios),
            "rule_setting": _digest(dict(bundle.rule_setting)),
            "policy": learned,
        }
    except (RecursionError, TypeError, ValueError) as error:
        raise _unknown(f"the values of the bundle cannot be read: {error!r}") from error


def _side(sources: ReturnSources, bundle: Bundle, policy: "_Policy | None") -> _Side:
    """묶음의 1층과 정책을 기록에서 찾고 운용 설정을 묶음의 값으로 만든다."""
    assert bundle.trial is not None and bundle.experiment_id is not None
    try:
        chosen = choose_attempt(
            sources.journal, sources.settings, sources.roll_start, bundle.attempt,
            allows_early_data=bundle.is_full_history or bundle.is_reverted,
        )  # fmt: skip
        if chosen.attempt.experiment_id != bundle.experiment_id:
            raise _unknown(f"attempt {bundle.attempt} is another experiment than the one of the bundle")
        tried = choose_policy(sources.allocations, bundle.trial, allows_equal_weight=True)
        setting = _setting(bundle, tried)
        if bundle.is_full_history:
            if sources.full_history is None:
                raise _unknown("the first layer learned from the full history, but its places are not given")
            require_eligible(sources.full_history, chosen.experiment, sources.settings)
        files, learned_to = tried.files, None
        if policy is not None:
            files, learned_to = policy.files, policy.learned_to
        if files is not None:
            load_policy(files, setting)
            learned_to = learned_to or _learned_to(sources, tried)
    except (OSError, RecursionError, StorageError, TargetsRefused, ValueError) as error:
        raise _unknown(str(error)) from error
    try:
        targets._require_after_holdout(chosen.attempt, sources.roll_start)
    except TargetsRefused as refused:
        raise ComparisonRefused(ComparisonRefusal.LEARNED_DAYS, str(refused)) from None
    return _Side(
        experiment_id=bundle.experiment_id,
        experiment=experiment_to_json(chosen.experiment),
        is_full_history=bundle.is_full_history,
        setting=json.dumps(setting.to_document()),
        files=None if files is None else dict(files),
        learned_to=learned_to,
    )


def _setting(bundle: Bundle, policy: ChosenPolicy) -> AllocationSetting:
    """묶음의 포트폴리오들을 운용 시도의 규칙과 주기로 굴리는 설정. 되만든 것이 묶음과 같지 않으면 거절한다."""
    setting = replace(
        policy.setting,
        portfolios={name: choice_from_resolved(item.resolved) for name, item in bundle.portfolios.items()},  # type: ignore[union-attr]
        exploration=None,
    )
    made = replace(
        bundle,
        portfolios=_bundle_portfolios(setting.choices()),
        rule=setting.rule,
        rule_setting=targets._rule_setting(replace(policy, setting=setting)),
    )
    if made.is_same(bundle) is not True:
        raise _unknown(f"allocation attempt {policy.trial} has another rule or setting than the bundle")
    return setting


def _learned_to(sources: ReturnSources, policy: ChosenPolicy) -> date:
    """운용 시도의 마지막 구간이 본 마지막 날. 검증 구간으로 바퀴를 골랐으므로 그 끝까지다."""
    try:
        fold = sources.allocations.read(policy.trial).result["allocation"]["folds"][-1]  # type: ignore[index]
        return max(date.fromisoformat(fold[name]["end"]) for name in ("training", "validation"))
    except (KeyError, IndexError, TypeError, ValueError) as error:
        raise ComparisonRefused(
            ComparisonRefusal.LEARNED_DAYS, f"allocation attempt {policy.trial} does not say what its policy learned: {error!r}"
        ) from None


@dataclass(frozen=True, slots=True, kw_only=True)
class _Policy:
    """다시 배운 정책의 파일과 배운 끝."""

    files: Mapping[str, bytes] = field(repr=False)
    learned_to: date


def _trained_again(sources: ReturnSources, bundle: Bundle, folder: str | os.PathLike[str] | None) -> _Policy | None:
    """같은 설정을 다시 배운 정책. 설정이나 1층이 묶음의 것이 아니면 거절한다. 폴더를 주지 않았으면 None."""
    if folder is None:
        return None
    place = Path(folder)
    if bundle.rule_setting is None or bundle.rule == _SIMPLE_RULE:
        raise _unknown(f"the bundle with the rule {bundle.rule} has no policy to replace")
    try:
        document = json.loads((place / DEPLOY_FILE).read_text(encoding="utf-8"))
        setting = AllocationSetting.from_document(document["setting"])
        request = PolicyTestRequest(setting=setting, seed_count=len(document["seeds"]))
        test_id = document["based_on"]["test_id"]
        learned_to = date.fromisoformat(document["training"]["end"])
        files = {name: (place / document["policy"] / name).read_bytes() for name in (POLICY_FILE, WEIGHTS_FILE)}
    except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError) as error:
        raise _unknown(f"{place / DEPLOY_FILE} is not a deployed policy: {error!r}") from error
    if setting.policy_id != bundle.rule_setting.get("setting_id"):
        raise _unknown("the policy was trained with another setting than the one of the bundle")
    if test_id != request.id(str(bundle.experiment_id), sources.settings.id):
        raise _unknown("the policy was tested with other predictions or research settings than those of the bundle")
    return _Policy(files=files, learned_to=learned_to)


def _read(
    path: Path, question: str, identities: Sequence[Mapping[str, object]], days: tuple[date, ...]
) -> ReturnComparison | None:
    try:
        found = ReturnComparison.from_document(json.loads(path.read_text(encoding="utf-8")))
        if (found.question, [found.first.identity, found.second.identity], found.days) != (question, list(identities), days):
            raise ValueError("it answers another question")
        return found
    except FileNotFoundError:
        return None
    except (OSError, RecursionError, ValueError) as error:
        raise ComparisonRefused(ComparisonRefusal.FAILED, f"the saved answer {path} cannot be read: {error}") from error


def _run(
    sources: ReturnSources, sides: Sequence[_Side], rolled: tuple[date, ...], days: tuple[date, ...], count: int, models: Path
) -> list[tuple[Decimal, ...]]:
    """새 프로세스에서 두 쪽을 차례로 굴려 days의 총자산을 받는다."""
    full = sources.full_history if any(side.is_full_history for side in sides) else None
    work = partial(
        _roll,
        sources.load_data,
        sources.provisional_days,
        None if full is None else full.load_data,
        None if full is None else full.first_day,
        tuple(sides),
        rolled,
        days,
        sources.settings.to_json(),
        roll_start=sources.roll_start,
        retrain_days=sources.retrain_days,
        trial_count=count,
        models_dir=str(models),
    )
    try:
        outcome = targets._run_process(work)
    except TargetsRefused as refused:
        raise ComparisonRefused(ComparisonRefusal.FAILED, str(refused)) from refused
    if isinstance(outcome, ComparisonRefused):
        raise outcome
    if not isinstance(outcome, list):
        raise ComparisonRefused(ComparisonRefusal.FAILED, str(getattr(outcome, "error", outcome)))
    return [tuple(Decimal(item) for item in values) for values in outcome]


def _roll(
    load_data: Callable[[date], DailyMarketData],
    provisional_days: ProvisionalDays,
    load_history: Callable[[date], DailyMarketData] | None,
    first_day: date | None,
    sides: tuple[_Side, ...],
    rolled: tuple[date, ...],
    days: tuple[date, ...],
    settings: str,
    *,
    roll_start: date,
    retrain_days: int,
    trial_count: int,
    models_dir: str,
) -> list[list[str]] | ComparisonRefused:
    """시세가 갖춰지고 확정되었는지 보고, 아침의 목표와 같은 셈으로 굴려 days의 총자산을 글로 낸다."""
    last = days[-1]

    def missing(message: str) -> ComparisonRefused:
        return ComparisonRefused(ComparisonRefusal.MISSING_DATA, message)

    try:
        if waiting := sorted(provisional_days(rolled[0], last)):
            return ComparisonRefused(
                ComparisonRefusal.NOT_FINAL, f"the prices of {len(waiting)} days are not final yet, the last is {waiting[-1]}"
            )
        data = targets._open_quotes(load_data, last)
        stored = {day for day in data.trading_days() if rolled[0] <= day <= last}
        if differing := sorted(stored ^ set(rolled)):
            shown = ", ".join(f"{day} only in the {'prices' if day in stored else 'calendar'}" for day in differing[:5])
            more = f" and {len(differing) - 5} more" if len(differing) > 5 else ""
            return missing(f"the trading days of the prices and of the calendar (market holidays) differ: {shown}{more}")
        for day in rolled:
            targets.check_adjusted_coverage(data, day)
        research = ResearchSettings.from_json(settings)
        history = None
        if load_history is not None and first_day is not None:
            history = TrainingHistory(
                data=PastMarketData(targets._open_quotes(load_history, last), last), first_day=first_day
            )
        if broken := _broken_model(Path(models_dir)):
            return ComparisonRefused(
                ComparisonRefusal.FAILED, f"the saved first layer model {broken} cannot be read; remove it to train it again"
            )
        made = [AllocationSetting.from_document(json.loads(side.setting)) for side in sides]
        # 정책은 예측 앞에 모두 읽는다. XGBoost가 계산한 프로세스에 PyTorch를 가져오면 죽는다.
        rules = [
            setting.build_rule() if side.files is None else load_policy(side.files, setting)
            for side, setting in zip(sides, made, strict=True)
        ]
        found = []
        for side, setting, rule in zip(sides, made, rules, strict=True):
            parts = allocation_parts(
                data=data,
                close_day=last,
                experiment=experiment_from_json(side.experiment),
                experiment_id=side.experiment_id,
                settings=research,
                setting=setting,
                rule=rule,
                roll_start=roll_start,
                retrain_days=retrain_days,
                trial_count=trial_count,
                models_dir=models_dir,
                history=history if side.is_full_history else None,
            )
            equities = {line.day: line.equity for line in parts.day.lines}
            if days[0] not in equities:
                return missing(f"the roll has no account yet on {days[0]}, the day before the compared days")
            found.append([str(equities[day]) for day in days])
        return found
    except (InputsUnavailable, MissingMarketDataError, TargetsRefused) as error:
        return missing(str(error))
    except PolicyUnusable as error:
        return ComparisonRefused(ComparisonRefusal.UNKNOWN_BUNDLE, str(error))


def _broken_model(folder: Path) -> Path | None:
    """앞의 견줌이 남긴 1층 모델 가운데 읽을 수 없는 것. 없으면 None. 쓰는 중이거나 쓰다 끊긴 임시 폴더는 보지 않는다."""
    for place in sorted(folder.iterdir()) if folder.is_dir() else ():
        if place.name.startswith(".") and place.name.endswith(".tmp"):
            continue
        try:
            load_experiment_model(place)
        except Exception:  # noqa: BLE001 - 깨진 파일은 어떤 오류로도 드러난다
            return place
    return None


def _digest(content: object) -> str:
    return hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()


def _canonical(content: object) -> str:
    return json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
