"""세 층의 후보, 사람이 할 수 있는 일, 남은 자리를 한눈에 보는 자료. 읽기만 하고 시세와 모델을 열지 않는다.

확인과 잠근 시험의 크기, 오류 글, 경로는 싣지 않는다. roboframework.agents에서 부르지 않는다.

@doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
"""

import copy
import json
import os
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from roboframework.backtest import HoldoutAttempt, HoldoutLedger, ResearchSettings, quarter_of
from roboframework.market import Market, require_aware

from .acceptance import CRITERIA, PORTFOLIO_CRITERIA, AcceptanceCriteria, may_enter
from .allocation import AllocationSetting, excess_t, is_research_allocation_document
from .catalog import CatalogSources, _allocation_validation, _Reader
from .choosing import DEFAULT_REFERENCE
from .confirmation import ConfirmationAttempt, ConfirmationLedger, PortfolioConfirmationAttempt
from .confirmation_run import chance_of_luck, confirmation_candidate
from .counted_run import returns_file
from .exploration_run import open_slot
from .exploration_slot import AccountDaysBook, ExplorationSlot
from .full_history import FULL_HISTORY_FIRST_DAY
from .gate1 import GATE1_FILE
from .journal import Attempt, AttemptStatus, ExperimentJournal
from .policy_test import DEPLOY_FILE, POLICY_MODEL_NAME, TEST_FILE, PolicyTestRequest
from .portfolio_choice import PortfolioChoice
from .portfolio_confirmation import is_same_strategy, portfolio_chance_of_luck
from .trade_gate import TrainingNotAllowed, require_trade_gate

# 층마다 관문 1을 지난 것 가운데 보일 수. 확인이나 시험을 한 것은 이 수와 관계없이 모두 보인다.
# @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
SHOWN_CANDIDATES = 20
_BAND = {"band_lower": "0.5", "band_upper": "2", "rebalance": "band", "speed": "1"}
# 2층의 합격 없이도 처음 실제 돈의 묶음에 들 수 있는 처음의 세 전략(Portfolio.md 5.1~5.3)과 처음 정한 값. 값이 하나라도
# 다르면 2층 합격이 있어야 한다. 전략의 기본값이 바뀌어도 이 값은 따라 바꾸지 않는다.
# @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
FIRST_STRATEGIES: Mapping[str, Mapping[str, object]] = {
    "cost_aware_top_equal": {
        "parameters": {"slots": "20"}, "settings": _BAND | {"exit_rank_multiple": "2", "uncalibrated": "rank_only"},
    },
    "low_volatility": {"parameters": {"slots": "20"}, "settings": _BAND | {"exit_rank_multiple": "2"}},
    "market_wide": {"parameters": {}, "settings": _BAND},
}  # fmt: skip
_TARGETS_FILE = re.compile(r"\d{4}-\d{2}-\d{2}\.json")
_CONDITION = re.compile(r"[a-z0-9_]+")
_INFLATED = "the value of selected candidates, so it is inflated"
_LAYER1_GATES = ("choosing", "confirmation", "stress", "locked_test", "cost")
# 명령에 넣는 자리의 설명. 응답에는 경로를 싣지 않으므로 사람이 바꿔 넣는다.
_PLACES = {
    "SETTINGS_FILE": "the research settings file",
    "DATA_DIR": "the market data folder",
    "JOURNAL_DIR": "the attempt journal folder",
    "ALLOCATION_DIR": "the allocation attempt folder",
    "TARGETS_DIR": "the daily targets folder",
    "POLICY_DIR": "the two-period test folder",
    "LAYER1_CONFIRMATION_DIR": "the layer 1 confirmation folder",
    "LAYER2_CONFIRMATION_DIR": "the layer 2 confirmation folder",
    "HOLDOUT_DIR": "the holdout ledger folder of all layers",
    "MARKET_HOLIDAYS_FILE": "the market holidays file",
    "REASON": "why the candidate is withdrawn",
    "MODEL_DIR": "any folder: the test is already recorded, so the model is not read again",
}
_MODEL_PLACE = re.compile(r"MODEL_(\d+)")
# 장부의 정책 시험을 운용 시도와 맞출 때 보는 씨앗의 수. 결과 파일에 적힌 수는 이것과 관계없이 본다.
_SEED_COUNTS = range(1, 33)
# 결과 파일의 씨앗의 수로 받는 가장 큰 값. 이보다 크면 깨진 것이다(씨앗을 모두 늘어놓아 ID를 셈한다).
_MAX_SEED_COUNT = 1000
# 강화학습과 견주는 단순한 규칙 둘(5.5의 excess_rule).
_SIMPLE_RULES = ("equal_weight", "inverse_volatility")
# 끝나지 않은 2층의 잠근 시험을 죽은 것으로 보고 같은 명령을 권할 때까지의 시간. 도는 중이면 명령이 거절한다.
# 끝난 때가 없는 기록도 시작한 뒤 이만큼이면 끝난 것으로 본다(5.7.2).
_DEAD_AFTER = timedelta(days=1)

type Gates = list[dict[str, Any]]


@dataclass(frozen=True, slots=True, kw_only=True)
class BundlePortfolio:
    """묶음의 포트폴리오 하나: 전략과 모든 값(글), 2층 확인을 거쳐 들어왔으면 그 후보 ID.

    @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
    """

    strategy: str
    parameters: Mapping[str, object]
    settings: Mapping[str, object]
    candidate_id: str | None = None

    @property
    def resolved(self) -> dict[str, object]:
        """2층 확인 장부의 `resolved`와 견줄 값."""
        return {"strategy": self.strategy, "parameters": dict(self.parameters), "settings": dict(self.settings)}


@dataclass(frozen=True, slots=True, kw_only=True)
class Bundle:
    """실제 돈에 함께 가는 것: 1층의 실험과 배운 날들, 포트폴리오들, 3층의 운용 시도와 규칙과 그 설정.

    is_full_history는 모든 날로 배운 모델, is_reverted는 그러다 시험한 길이로 돌아간 모델이다. 포트폴리오의 값이나,
    trial이 있는데 rule_setting이 None이면 그날의 선택과 설정을 모른다. fingerprint는 운용 시도의 정책이 아니라 가리키는
    파일의 다시 배운 정책을 썼을 때만 있는 그 지문이다.

    @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
    """

    attempt: int | None
    experiment_id: str | None
    is_full_history: bool
    portfolios: Mapping[str, BundlePortfolio | None]
    trial: int | None
    rule: str | None
    rule_setting: Mapping[str, object] | None = None
    is_reverted: bool = False
    # 달마다 바뀌는 값이라 같은 묶음인지에는 들지 않는다.
    fingerprint: str | None = field(default=None, compare=False)
    holdout_warm_start: bool = field(default=False, compare=False)

    def is_same(self, other: "Bundle") -> bool | None:
        """같은 묶음이면 참, 다르면 거짓, 옛 파일이라 모르면 None. 시도의 번호, 포트폴리오의 이름과 차례, 후보 ID는 보지 않는다.

        @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
        """
        choices = [
            None if None in items else sorted(json.dumps(item.resolved, sort_keys=True) for item in items)  # type: ignore[union-attr]
            for items in (list(self.portfolios.values()), list(other.portfolios.values()))
        ]
        settings = (self.rule_setting, other.rule_setting)
        if (
            (self.experiment_id, self.is_full_history, self.is_reverted, self.trial is None, self.rule)
            != (other.experiment_id, other.is_full_history, other.is_reverted, other.trial is None, other.rule)
            or len(self.portfolios) != len(other.portfolios)
            or (None not in choices and choices[0] != choices[1])
            or (None not in settings and settings[0] != settings[1])
        ):
            return False
        is_unknown = None in choices or (self.trial is not None and None in settings)
        return None if is_unknown else True


@dataclass(frozen=True, slots=True, kw_only=True)
class Shortfall:
    """자격이 모자란 까닭 하나. reason이 unknown이면 source가 읽지 못한 쪽의 이름이다.

    @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
    """

    layer: str
    name: str | None
    reason: str
    source: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Eligibility:
    """그날의 자격. is_qualified는 참, 거짓, 모르면 None이고, shortfalls는 거짓이거나 모르는 까닭이다.

    @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
    """

    is_qualified: bool | None
    shortfalls: tuple[Shortfall, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CandidateSources:
    """읽는 곳: 기록과 목표와 정책 시험의 폴더, 연구 설정 파일, 세 장부의 폴더, 설정한 운용 시도 번호. 모르면 None.

    live_ledger는 실전 장부의 폴더이고, None이면 실전이 없는 것이다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """

    journal: str | os.PathLike[str]
    allocations: str | os.PathLike[str]
    targets: str | os.PathLike[str]
    policy_tests: str | os.PathLike[str]
    settings: str | os.PathLike[str] | None = None
    prediction_confirmations: str | os.PathLike[str] | None = None
    portfolio_confirmations: str | os.PathLike[str] | None = None
    locked_tests: str | os.PathLike[str] | None = None
    allocation_trial: int | None = None
    live_ledger: str | os.PathLike[str] | None = None


def read_bundle(document: Mapping[str, Any]) -> Bundle:
    """목표 파일의 내용에서 실제 돈의 후보 묶음을 읽는다. 시험 중이면 뺀 쪽이다. 형식이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
    """
    try:
        _check_targets(document)
    except (AttributeError, KeyError, TypeError) as error:
        raise ValueError(f"not a daily targets document: {error!r}") from error
    allocation = document.get("allocation") or {}
    warm_start = allocation.get("holdout_warm_start", False)
    if not isinstance(warm_start, bool) or (warm_start and (
        document.get("account") not in (None, "paper") or allocation.get("source") != "deployed"
    )):
        raise ValueError("the holdout warm start is for a deployed paper policy")
    trial = (allocation.get("exploration") or {}).get("trial")
    choices = allocation.get("choices") if trial is None else allocation.get("choices_without_trial")
    if choices is None:
        # 이 칸이 생기기 전의 파일이다.
        portfolios: dict[str, BundlePortfolio | None] = {
            name: None for name in sorted(allocation.get("weights") or ()) if name != trial
        }
    else:
        portfolios = _bundle_portfolios(choices)
    return Bundle(
        attempt=document["attempt"],
        experiment_id=document["experiment_id"],
        is_full_history=(document.get("full_history") or {}).get("used") == "full",
        is_reverted=(document.get("full_history") or {}).get("used") == "tested",
        portfolios=portfolios,
        trial=allocation.get("trial"),
        rule=allocation.get("rule"),
        rule_setting=allocation.get("rule_setting"),
        fingerprint=allocation.get("fingerprint") if allocation.get("source") == "deployed" else None,
        holdout_warm_start=warm_start,
    )


def judge_bundles(sources: CandidateSources, bundles: Mapping[date, Bundle]) -> dict[date, Eligibility]:
    """주문할 날마다 그날의 묶음이 실제 돈의 자격이 있었는지. 그날 앞에 끝난 기록만 본다.

    @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
    """
    for day in bundles:
        if type(day) is not date:
            raise TypeError(f"day must be a date, got {day!r}")
    records = _Records(sources)
    records.read_records()
    found = {}
    for day, bundle in bundles.items():
        missing = tuple(records.before(day).shortfalls(bundle))
        certain = any(item.reason != "unknown" for item in missing)
        found[day] = Eligibility(is_qualified=False if certain else None if missing else True, shortfalls=missing)
    return found


def show_candidates(sources: CandidateSources, *, now: datetime) -> dict[str, Any]:
    """지금의 묶음, 할 일, 층마다의 후보, 남은 자리. 읽지 못한 쪽은 null이고 unreadable에 이름과 까닭이 있다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    require_aware(now, "now")
    return _View(sources, now).document()


class _Records:
    """운용 시도와 세 장부, 정책 시험을 한 번 읽은 것과 묶음의 자격. 읽지 못한 쪽은 None이고 unreadable에 적는다."""

    def __init__(self, sources: CandidateSources) -> None:
        self.sources = sources
        self.unreadable: list[dict[str, Any]] = []
        # 언제 끝났는지 읽을 수 없는 잠근 시험과 정책 시험의 ID.
        self.undated: set[str] = set()

    def read_records(self) -> None:
        self.allocations = self._journal("allocations", self.sources.allocations, "allocation")
        self.trials = self._trials()
        self.confirmed: tuple[ConfirmationAttempt, ...] | None = self._folder(
            "prediction_confirmations", self.sources.prediction_confirmations, _read_confirmations
        )
        self.confirmed2: tuple[PortfolioConfirmationAttempt, ...] | None = self._folder(
            "portfolio_confirmations",
            self.sources.portfolio_confirmations,
            _read_portfolio_confirmations,
        )
        self.tests: tuple[HoldoutAttempt, ...] | None = self._folder("locked_tests", self.sources.locked_tests, _read_holdout)
        self.policy_tests = self._policy_tests(Path(self.sources.policy_tests))
        self.trial_tests = self._tests_of_trials()
        if unmatched := self._unmatched_policy_tests():
            self._miss("policy_tests", "unmatched_records", unmatched)
        self.undated = {item.experiment_id for item in self.tests or () if not _has_day(_judged_on, item)}
        self.undated |= {
            test_id for test_id, (_, document) in (self.policy_tests or {}).items() if not _has_day(_finished_on, document)
        }

    def _miss(self, name: str, why: str, count: int | None = None) -> None:
        if all(item["name"] != name for item in self.unreadable):
            self.unreadable.append({"name": name, "why": why, "count": count})

    def _broken_records(self, name: str, count: int) -> None:
        """기록 count개가 깨졌다고 적는다. 앞에 적은 수가 있으면 더 큰 이것으로 바꾼다."""
        if count:
            self.unreadable = [item for item in self.unreadable if (item["name"], item["why"]) != (name, "broken_records")]
            self._miss(name, "broken_records", count)

    def _lost(self, *names: str) -> bool:
        return any(item["name"] in names for item in self.unreadable)

    def _file[T](self, name: str, path: object, load: Callable[[Path], T], *, folder: bool = False) -> T | None:
        if path is None:
            self._miss(name, "not_given")
            return None
        place = Path(path)  # type: ignore[arg-type]
        try:
            if not place.exists():
                self._miss(name, "missing")
                return None
            if folder:
                # glob은 권한이 없는 폴더를 조용히 비어 있다고 본다. 여기서 오류로 드러낸다.
                with os.scandir(place) as entries:
                    for entry in entries:
                        if entry.is_dir():
                            os.listdir(entry.path)
            return load(place)
        except Exception:  # noqa: BLE001 - 한쪽이 깨져도 나머지를 보인다. 오류 글에는 경로나 값이 있어 싣지 않는다
            self._miss(name, "broken")
            return None

    def _folder[T](self, name: str, path: object, load: Callable[[Path], T]) -> T | None:
        return self._file(name, path, load, folder=True)

    def _journal(self, name: str, path: object, kind: str) -> _Reader | None:
        catalog = CatalogSources(journal=self.sources.journal, allocations=self.sources.allocations)
        reader = self._folder(name, path, lambda _: _Reader(catalog, kind))
        if reader is None:
            return None
        if kind == "prediction":
            for number in reader.numbers:
                attempt = reader.read(number)
                if isinstance(attempt, Attempt) and not _is_usable(attempt):
                    # 이 자료의 어디에서도 쓰지 않게, 읽을 수 없는 기록과 같게 둔다.
                    reader.cache[number] = {"number": number, "status": "broken"}
        self._broken_records(name, reader.broken_count)
        return reader

    def _trials(self) -> dict[int, tuple[Attempt, AllocationSetting, str]]:
        """신청을 풀 수 있는 운용 시도의 번호마다 (시도, 운용 설정, 예측을 낸 실험)."""
        found: dict[int, tuple[Attempt, AllocationSetting, str]] = {}
        for number in () if self.allocations is None else self.allocations.numbers:
            attempt = self.allocations.read(number)  # type: ignore[union-attr]
            if not isinstance(attempt, Attempt) or is_research_allocation_document(attempt.experiment):
                continue
            try:
                setting = AllocationSetting.from_document(attempt.experiment["setting"])  # type: ignore[arg-type]
                source = attempt.experiment["predictions"]["experiment_id"]  # type: ignore[index]
                _require_id(source)
                _require_id(attempt.settings_id)
                _require_sendable([setting.id, attempt.proposed_by])
            except Exception:  # noqa: BLE001 - 깨진 신청 하나가 나머지를 막지 않게 한다
                continue
            found[number] = (attempt, setting, source)
        return found

    def _policy_tests(self, root: Path) -> dict[str, tuple[Path, Mapping[str, Any]]] | None:
        """정책 시험의 ID마다 폴더와 결과. 폴더가 없으면 시험이 없는 것이다."""
        try:
            root.stat()
        except (FileNotFoundError, NotADirectoryError):
            return {}
        except OSError:
            # 위의 폴더를 읽지 못해 있는지 모른다.
            self._miss("policy_tests", "broken")
            return None

        def load(path: Path) -> dict[str, tuple[Path, Mapping[str, Any]]]:
            found = {}
            for file in sorted(path.glob(f"*/{TEST_FILE}")):
                document = json.loads(file.read_text(encoding="utf-8"))
                if type(document["passed"]) is not bool or not isinstance(document["id"], str):
                    raise ValueError("not a two-period test")
                if any(type(document[part]["passed"]) is not bool for part in ("early", "late")):
                    raise ValueError("not a two-period test")
                if document["passed"] is not (document["early"]["passed"] and document["late"]["passed"]):
                    raise ValueError("the result of the two-period test does not match its periods")
                if type(document["seed_count"]) is not int or type(document["rounds"]["chosen"]) is not int:
                    raise ValueError("not a two-period test")
                if not 1 <= document["seed_count"] <= _MAX_SEED_COUNT or document["rounds"]["chosen"] < 1:
                    raise ValueError("not a two-period test")
                # 운용할 정책이 있는지 볼 수 없으면 여기서 드러낸다.
                (file.parent / "deploy" / DEPLOY_FILE).exists()
                found[document["id"]] = (file.parent, document)
            return found

        return self._folder("policy_tests", root, load)

    # 관문

    def _locked_gates(self, candidate: str, layer: int, criteria: AcceptanceCriteria) -> Gates:
        """관문 4와 5. 기록이 여럿이면 합격이 아닌 것을 보인다. 지날 때까지 되풀이한 것을 합격으로 보지 않는다."""
        if self.tests is None:
            return [_gate("locked_test", None), _gate("cost", None)]
        found = [_judge_locked(item, layer, criteria.version) for item in self.tests if item.experiment_id == candidate]
        if not found:
            return [_gate("locked_test", "not_yet"), _gate("cost", "not_yet")]
        return next((gates for gates in found if any(gate["status"] != "passed" for gate in gates)), found[-1])

    def _gates1(self, candidate: str, choosing: Mapping[str, Any] | None) -> tuple[Gates, dict[str, Any] | None]:
        """1층의 관문들과, 합격했으면 시도 33을 바꾸는 조건."""
        record = next((item for item in self.confirmed or () if item.candidate_id == candidate), None)
        first = _gate("choosing", "not_yet", ["not_measured"])
        if choosing is not None:
            failed = _choosing_failures(choosing)
            first = _gate("choosing", "failed" if failed else "passed", failed)
        gates = [first, *_judge_confirmation(record, CRITERIA.version), *self._locked_gates(candidate, 1, CRITERIA)]
        if not _is_accepted(gates):
            return gates, None
        names: set[str] = set()
        for item in self.tests or ():
            if item.experiment_id == candidate:
                part = (item.measures or {}).get("replacement")
                names |= set(_names(part.get("failed_conditions"))) if isinstance(part, Mapping) else {"not_measured"}
        return gates, {
            "passed": may_enter(is_accepted=True, failed_replacement=names), "failed_conditions": sorted(names),
        }  # fmt: skip

    def _tests_of_trials(self) -> dict[str, tuple[int, tuple[str, str, str]]]:
        """있을 수 있는 정책 시험의 ID마다 운용 시도의 번호와, 그 시도가 든 후보(설정, 예측, 연구 설정)."""
        found: dict[str, tuple[int, tuple[str, str, str]]] = {}
        counts = {*_SEED_COUNTS, *(item["seed_count"] for _, item in (self.policy_tests or {}).values())}
        for number, (attempt, setting, source) in self.trials.items():
            if setting.rule == "grpo" and attempt.status is AttemptStatus.SUCCEEDED:
                key = (setting.id, source, attempt.settings_id)
                for seeds in counts:
                    test_id = PolicyTestRequest(setting=setting, seed_count=seeds).id(source, attempt.settings_id)
                    found[test_id] = (number, key)
        return found

    def _unmatched_policy_tests(self) -> int:
        """홀드아웃 장부의 정책 시험 가운데 결과도 없고 어느 운용 시도의 것인지도 모르는 것의 수."""
        return sum(
            item.model_name == POLICY_MODEL_NAME
            and item.experiment_id not in self.trial_tests
            and item.experiment_id not in (self.policy_tests or {})
            for item in self.tests or ()
        )

    def trial_tests_of(self, number: int) -> set[str]:
        """운용 시도 number와 같은 후보의, 있을 수 있는 정책 시험의 ID."""
        attempt, setting, source = self.trials[number]
        key = (setting.id, source, attempt.settings_id)
        return {test_id for test_id, (_, candidate) in self.trial_tests.items() if candidate == key}

    def _policy_gate(self, number: int) -> tuple[dict[str, Any], tuple[int, Path, Mapping[str, Any]] | None]:
        """두 구간 시험의 관문과, 그 결과의 운용 시도·폴더·내용. 결과가 여럿이면 지나지 못한 것이 먼저다.

        같은 설정과 예측이면 씨앗과 씨앗의 수가 달라도 한 후보의 시험이다.
        """
        if self.trials[number][1].rule != "grpo":
            return _gate("two_period_test", "not_needed"), None
        own = {test_id: self.trial_tests[test_id][0] for test_id in self.trial_tests_of(number)}
        found = [(own[test_id], *item) for test_id, item in (self.policy_tests or {}).items() if test_id in own]
        if found:
            worst = min(found, key=lambda item: item[2]["passed"])
            failed = [part for part in ("early", "late") if not worst[2][part]["passed"]]
            return _gate("two_period_test", "passed" if worst[2]["passed"] else "failed", failed), worst
        if self.policy_tests is None or self.tests is None:
            return _gate("two_period_test", None), None
        begun = any(item.experiment_id in own for item in self.tests)
        return _gate("two_period_test", "not_yet", ["not_finished"] if begun else []), None

    # 묶음의 자격

    def before(self, day: date) -> "_Records":
        """day 앞에 끝난 것만 남긴 기록. 그때 돌고 있던 것은 끝나지 않은 것으로, 그 뒤에 시작한 것은 없는 것으로 본다."""
        found = copy.copy(self)
        found.undated = set()
        found.confirmed = _confirmations_before(self.confirmed, day)
        found.confirmed2 = _confirmations_before(self.confirmed2, day)
        if self.tests is not None:
            tests = []
            for item in self.tests:
                if _korean_date(item.started_at) >= day:
                    continue
                try:
                    is_known = _judged_on(item) < day
                except ValueError:
                    found.undated.add(item.experiment_id)
                    continue
                tests.append(item if is_known else _unfinished(item))
            found.tests = tuple(tests)
        if self.policy_tests is not None:
            found.policy_tests = {}
            for test_id, (folder, document) in self.policy_tests.items():
                try:
                    finished = _finished_on(document)
                except ValueError:
                    found.undated.add(test_id)
                    continue
                if finished < day:
                    found.policy_tests[test_id] = (folder, document)
        return found

    def without_future(self, today: date) -> "_Records":
        """끝난 때가 today보다 뒤로 적힌 시험은 끝나지 않은 것으로 본 기록."""
        found = copy.copy(self)
        found.tests = self.tests and tuple(
            _unfinished(item) if _has_day(_judged_on, item) and _judged_on(item) > today else item for item in self.tests
        )
        found.policy_tests = self.policy_tests and {
            test_id: item
            for test_id, item in self.policy_tests.items()
            if not (_has_day(_finished_on, item[1]) and _finished_on(item[1]) > today)
        }
        return found

    def shortfalls(self, bundle: Bundle) -> list[Shortfall]:
        """처음 실제 돈의 자격(EngineEvolution.md 7.4의 1)이 모자란 까닭. 한눈 보기와 날마다의 판정이 함께 쓴다."""
        return [*self._shortfalls1(bundle), *self._shortfalls2(bundle), *self._shortfalls3(bundle)]

    def _shortfalls1(self, bundle: Bundle) -> list[Shortfall]:
        if bundle.experiment_id is None:
            return [Shortfall(layer="prediction", name=None, reason="none")]
        name = f"attempt {bundle.attempt}"
        candidate = confirmation_candidate([bundle.experiment_id])
        found = []
        if self.confirmed is None or self.tests is None or candidate in self.undated:
            source = "prediction_confirmations" if self.confirmed is None else "locked_tests"
            found.append(Shortfall(layer="prediction", name=name, reason="unknown", source=source))
        else:
            gates, replacement = self._gates1(candidate, None)
            if not _is_accepted(gates):
                found.append(Shortfall(layer="prediction", name=name, reason="not_accepted"))
            elif replacement is None or not replacement["passed"]:
                found.append(Shortfall(layer="prediction", name=name, reason="may_not_replace_33"))
        # 모든 날로 배우다 견줌으로 돌아간 것은 자격이 있다(EngineEvolution.md 7.4의 2).
        if not (bundle.is_full_history or bundle.is_reverted):
            found.append(Shortfall(layer="prediction", name=name, reason="not_full_history"))
        return found

    def _shortfalls2(self, bundle: Bundle) -> list[Shortfall]:
        if not bundle.portfolios:
            return [Shortfall(layer="portfolio", name=None, reason="none")]
        found = []
        for name, item in sorted(bundle.portfolios.items()):
            reason, source = self._portfolio_shortfall(name, item, bundle.experiment_id)
            if reason is not None:
                found.append(Shortfall(layer="portfolio", name=name, reason=reason, source=source))
        return found

    def _portfolio_shortfall(
        self, name: str, item: BundlePortfolio | None, experiment_id: str | None
    ) -> tuple[str | None, str | None]:
        """2층의 전략 하나의 까닭과 읽지 못한 쪽. 자격이 있으면 둘 다 None이다."""
        if item is None:
            return "unknown", "targets"
        if item.candidate_id is None and item.resolved == {"strategy": item.strategy, **FIRST_STRATEGIES.get(item.strategy, {})}:
            return None, None
        if self.confirmed2 is None or self.tests is None:
            return "unknown", "portfolio_confirmations" if self.confirmed2 is None else "locked_tests"
        records = [record for record in self.confirmed2 if record.is_counted and _is_record_of(record, name, item)]
        if any(record.candidate_id in self.undated for record in records):
            return "unknown", "locked_tests"
        if any(not _is_readable(record) for record in records):
            return "unknown", "portfolio_confirmations"
        accepted = [
            record
            for record in records
            if _is_accepted(
                [
                    *_judge_confirmation(record, PORTFOLIO_CRITERIA.version),
                    *self._locked_gates(record.candidate_id, 2, PORTFOLIO_CRITERIA),
                ]
            )
        ]
        if not accepted:
            return "not_accepted", None
        # 합격한 것은 그때의 규칙과 값이다. 그 뒤에 바뀐 것을 돌렸으면 합격한 전략이 아니다.
        accepted = [record for record in accepted if is_same_strategy(record.portfolio, item.resolved)]
        if not accepted:
            return "rules_changed", None
        # 예측을 쓰는 합격 전략은 그 1층의 예측으로 확인했거나 다시 보기를 지났어야 한다(Portfolio.md 12.6).
        if experiment_id is None or any(
            not _uses_forecast(record)
            or record.portfolio["predictions"] == experiment_id
            or self._passed_reviews(experiment_id, record.portfolio["resolved"])
            for record in accepted
        ):
            return None, None
        return "needs_review", None

    def _passed_reviews(self, predictions: str, resolved: Mapping[str, Any]) -> list[PortfolioConfirmationAttempt]:
        """같은 전략을 이 예측으로 다시 보아 지금 판으로 지난 기록들."""
        return [
            item
            for item in self.confirmed2 or ()
            if not item.is_counted
            and item.passed
            and item.criteria_version == PORTFOLIO_CRITERIA.version
            and item.portfolio["predictions"] == predictions
            and is_same_strategy(item.portfolio, resolved)
        ]

    def _shortfalls3(self, bundle: Bundle) -> list[Shortfall]:
        if bundle.trial is None:
            return [Shortfall(layer="policy", name=None, reason="none")]
        name = f"allocation attempt {bundle.trial}"
        unknown = Shortfall(layer="policy", name=name, reason="unknown", source="allocations")
        numbers = () if self.allocations is None else self.allocations.numbers
        configured = self.sources.allocation_trial
        if bundle.trial not in numbers or (configured is not None and configured not in numbers):
            # 기록에 없는 번호다. 시험이 필요 없는 규칙이라고 목표 파일이 적었어도 확인할 수 없다.
            return [unknown]
        trial = self.allocations.read(bundle.trial)
        if isinstance(trial, Attempt) and is_research_allocation_document(trial.experiment):
            return [unknown]
        if bundle.rule == "equal_weight":
            return []
        found = []
        known = bundle.trial in self.trials
        if bundle.rule == "grpo" and bundle.experiment_id is not None:
            # 정책은 지금 1층의 예측으로 배우고 시험한 것이어야 한다. 시험은 운용 시도의 예측으로 찾으므로 그것을 본다.
            learned = (bundle.rule_setting or {}).get("predictions")
            tested = self.trials[bundle.trial][2] if known else None
            if any(item is not None and item != bundle.experiment_id for item in (learned, tested)):
                found.append(Shortfall(layer="policy", name=name, reason="other_predictions"))
            elif learned is None and known:
                found.append(replace(unknown, source="targets"))
        if not known:
            return [*found, unknown]
        own = self.trial_tests_of(bundle.trial)
        status = self._policy_gate(bundle.trial)[0]["status"]
        if not own.isdisjoint(self.undated):
            found.append(replace(unknown, source="locked_tests" if self.tests is None else "policy_tests"))
        elif status is None:
            found.append(replace(unknown, source="policy_tests" if self.policy_tests is None else "locked_tests"))
        elif status != "passed":
            found.append(Shortfall(layer="policy", name=name, reason="not_tested"))
        return found

class _View(_Records):
    """한눈에 보는 자료 하나: 기록에 시도 기록, 탐색 자리, 목표를 더 읽어 층의 줄과 할 일을 만든다."""

    def __init__(self, sources: CandidateSources, now: datetime) -> None:
        super().__init__(sources)
        self.now = now
        self.quarter = quarter_of(now.astimezone(Market.KR.timezone).date())
        self.blocked: list[dict[str, Any]] = []
        # 줄에 실을 칸이 깨진 2층 확인의 이름.
        self.broken2: set[str] = set()
        # 층마다 차례대로 놓은 모든 줄. 할 일은 보이는 것만이 아니라 여기서 찾는다.
        self.rows: dict[str, list[dict[str, Any]]] = {}
        self.settings: ResearchSettings | None = self._file("settings", sources.settings, _read_settings)
        self.journal = self._journal("journal", sources.journal, "prediction")
        self.read_records()
        self.slot = self._slot()
        self.targets: list[Path] | None = self._folder("targets", sources.targets, _target_files)
        self.paper_file = self._paper_file()
        # 층의 줄은 지금의 묶음과 할 일이 함께 쓴다.
        self.predictions = self._predictions()
        self.portfolios = self._portfolios()
        self.policies = self._policies()

    def document(self) -> dict[str, Any]:
        found = {
            "created_at": self.now.isoformat(),
            "quarter": self.quarter,
            "now": {"paper": self._paper(), "live": self._live()},
            "next": [item for item in (self._next1(), self._next2(), self._next3()) if item is not None],
            "layers": {"prediction": self.predictions, "portfolio": self.portfolios, "policy": self.policies},
            "slots": self._slots(),
        }
        return found | {"blocked": self.blocked, "unreadable": self.unreadable}

    # 읽기

    def _block(self, layer: str, action: str, name: str | None, why: str) -> None:
        """할 일이 있는데 내지 못한 까닭. 층, 일, 까닭이 같으면 앞의 후보 하나만 적는다."""
        if all((item["layer"], item["action"], item["why"]) != (layer, action, why) for item in self.blocked):
            self.blocked.append({"layer": layer, "action": action, "name": name, "why": why})

    def _slot(self) -> ExplorationSlot | None:
        number = self.sources.allocation_trial
        if number is None:
            self._miss("allocation_trial", "not_given")
            return None
        if self.allocations is None:
            return None
        if number not in self.allocations.numbers:
            self._miss("allocation_trial", "missing")
            return None
        return self._file(
            "exploration", self.sources.allocations, lambda path: open_slot(ExperimentJournal(path), number)
        )

    def _paper_file(self) -> dict[str, Any] | None:
        """가장 늦은 목표 파일. 없으면 None이고, 읽을 수 없으면 targets를 읽지 못한 것으로 적는다."""
        if not self.targets:
            return None
        found = self._file("targets", self.targets[-1], _read_targets)
        if found is None:
            self.targets = None
        return found

    # 지금의 묶음

    def _paper(self) -> dict[str, Any] | None:
        file = self.paper_file
        if file is None or self.targets is None:
            return None
        prediction = None
        if file["chosen_by"] != "none":
            prediction = {
                "number": file["attempt"],
                "experiment_id": file["experiment_id"],
                "is_full_history": (file.get("full_history") or {}).get("used") == "full",
            }
        allocation = file.get("allocation")
        policy = None if allocation is None else {"trial": allocation["trial"], "rule": allocation["rule"]}
        portfolios = [] if allocation is None else [self._running(name, allocation) for name in sorted(allocation["weights"])]
        return {
            "targets_day": file["day"],
            "since": self._since(self.targets, _bundle(file)),
            "prediction": prediction,
            "portfolios": portfolios,
            "policy": policy,
            "unqualified": [
                {"layer": item.layer, "name": item.name, "reason": item.reason}
                for item in self.without_future(_korean_date(self.now)).shortfalls(self._bundle_now(file))
            ],
        }  # fmt: skip

    def _live(self) -> dict[str, Any] | None:
        """실전 장부의 지금 묶음. 장부를 주지 않았거나 아직 넣은 것이 없으면 None, 모르면 None이고 unreadable에 live가 있다."""
        if self.sources.live_ledger is None:
            return None
        # trading도 이 패키지를 함수 안에서 가져온다. 장부를 준 때만 가져와 서로 물리지 않게 한다.
        from roboframework.trading.bundle_month import same_bundle
        from roboframework.trading.live_ledger import LEDGER_FILE_NAME, read_ledger

        def load(path: Path) -> dict[str, Any] | None:
            ledger = read_ledger(path.parent)
            now = ledger.current
            if now is None:
                return None
            since = now.first_day
            while True:
                # 바로 앞날에 쓰인 것: 그날까지 시작한 것 가운데 가장 늦게 적은 것이다. 하루도 쓰이지 않은 것은 여기에 나오지 않는다.
                before = next((item for item in reversed(ledger.entered) if item.first_day < since), None)
                if before is None:
                    break
                one, other = before.bundle, now.bundle
                if not (one is other if one is None or other is None else same_bundle(one, other)):
                    break
                since = before.first_day
            found: dict[str, Any] = {
                "targets_day": None, "since": since.isoformat(), "prediction": None, "portfolios": [], "policy": None,
                "unqualified": None,
            }  # fmt: skip
            if now.bundle is not None:
                bundle = now.bundle.to_document()
                for item in bundle["choices"]:
                    _require_id(item["strategy"])
                length = ledger.tested_length
                is_reverted = (
                    length is not None
                    and length.experiment_id == bundle["experiment_id"]
                    and length.first_day <= _korean_date(self.now)
                )
                found |= {
                    "prediction": {
                        "number": self._only_attempt(bundle["experiment_id"]),
                        "experiment_id": bundle["experiment_id"],
                        "is_full_history": False if is_reverted else None,
                    },
                    "portfolios": [
                        {"name": None, "strategy": strategy, "status": None}
                        for strategy in sorted(item["strategy"] for item in bundle["choices"])
                    ],
                    "policy": {"trial": bundle["trial"], "rule": bundle["rule"]},
                }
            _require_sendable(found)
            return found

        return self._file("live", Path(self.sources.live_ledger) / LEDGER_FILE_NAME, load)

    def _only_attempt(self, experiment_id: str) -> int | None:
        """그 실험의 성공한 시도가 하나뿐이면 그 번호. 장부는 시도의 번호를 적지 않는다."""
        attempts = [] if self.journal is None else [self.journal.read(number) for number in self.journal.numbers]
        found = [
            item.number
            for item in attempts
            if isinstance(item, Attempt) and item.experiment_id == experiment_id and item.status is AttemptStatus.SUCCEEDED
        ]
        return found[0] if len(found) == 1 else None

    @staticmethod
    def _since(files: Sequence[Path], bundle: object) -> str | None:
        since = files[-1].stem
        for path in reversed(files[:-1]):
            try:
                same = _bundle(_read_targets(path)) == bundle
            except Exception:  # noqa: BLE001 - 읽을 수 없는 날이 있으면 언제부터인지 모른다
                return None
            if not same:
                break
            since = path.stem
        return since

    def _bundle_now(self, file: Mapping[str, Any]) -> Bundle:
        """목표 파일의 묶음. 선택을 적지 않은 옛 파일이면, 그 파일을 낸 운용 시도의 지금 탐색 자리로 채운다."""
        found = read_bundle(file)
        allocation = file.get("allocation")
        if allocation is None or "choices" in allocation or not self._is_slot_of(allocation):
            return found
        assert self.slot is not None
        running, trial = self.slot.running, self.slot.running.trial
        names = allocation["weights"].keys()
        portfolios = dict.fromkeys(names) | {
            name: item for name, item in _bundle_portfolios(running.choices()).items() if name in names
        }
        if trial is not None and trial in names:
            before = _bundle_portfolios(running.without_trial().choices())
            portfolios = {name: before.get(name) for name in {*names, *before} - {trial}}
        return replace(found, portfolios=portfolios)

    def _is_slot_of(self, allocation: Mapping[str, Any]) -> bool:
        """탐색 자리를 읽었고 이 목표를 낸 운용 시도의 것이면 참."""
        return self.slot is not None and allocation["trial"] == self.sources.allocation_trial

    def _running(self, name: str, allocation: Mapping[str, Any]) -> dict[str, Any]:
        if "choices" in allocation:
            item = allocation["choices"][name]
            is_trial = (allocation.get("exploration") or {}).get("trial") == name
            status = "trying" if is_trial else "initial" if item["candidate_id"] is None else "kept"
            return {"name": name, "strategy": item["strategy"], "status": status}
        choice = None if self.slot is None else self.slot.running.portfolios.get(name)
        if choice is None or self.slot is None or not self._is_slot_of(allocation):
            # 선택을 적지 않은 옛 파일이고, 목표를 낸 뒤 운용 설정이 바뀌었으면 그 이름이 무엇이었는지 모른다.
            return {"name": name, "strategy": None, "status": None}
        lines = {} if self.slot.running.exploration is None else self.slot.running.exploration.lines
        status = "trying" if self.slot.running.trial == name else "kept" if name in lines else "initial"
        return {"name": name, "strategy": choice.strategy, "status": status}

    # 층의 줄

    def _predictions(self) -> dict[str, Any] | None:
        if self.journal is None or self.confirmed is None:
            return None
        reference = self.journal.read(DEFAULT_REFERENCE) if DEFAULT_REFERENCE in self.journal.numbers else None
        incumbent = reference.experiment_id if isinstance(reference, Attempt) else None
        paper = (self.paper_file or {}).get("experiment_id")
        used = None if paper is None else confirmation_candidate([paper])
        chosen: dict[str, tuple[Attempt, dict[str, Any] | None]] = {}
        # 지금 쓰는 것이 후보가 아니면(시도 33, 합친 예측) 따로 두어 세지 않는다.
        outside: dict[str, tuple[Attempt, dict[str, Any] | None]] = {}
        broken = self.journal.broken_count
        for number in self.journal.numbers:
            attempt = self.journal.read(number)
            if not isinstance(attempt, Attempt):
                continue
            place = chosen if _is_candidate(attempt) and attempt.experiment_id != incumbent else outside
            if place is outside and (attempt.experiment_id != paper or attempt.status is not AttemptStatus.SUCCEEDED):
                continue
            try:
                _require_sendable(attempt.proposed_by)
                value = _read_choosing(self.journal.journal.read_file(number, GATE1_FILE))
            except Exception:  # noqa: BLE001 - 깨진 값 하나가 나머지를 막지 않게 한다
                broken += 1
                continue
            candidate = confirmation_candidate([attempt.experiment_id])
            # 값이 있는 가장 늦은 번호의 것이다. 좋은 쪽을 고르지 않는다.
            if value is not None or candidate not in place or place[candidate][1] is None:
                place[candidate] = (attempt, value)
        self._broken_records("journal", broken)
        count = len(self.journal.numbers)
        seen = {item.candidate_id for item in self.confirmed}
        seen |= {item.experiment_id for item in self.tests or ()} & chosen.keys()
        ready = seen | {
            candidate for candidate, (_, value) in chosen.items() if value is not None and not _choosing_failures(value)
        }
        rows = [
            self._row1(
                candidate, *(chosen.get(candidate) or outside.get(candidate) or (None, None)), count,
                is_used=candidate == used, is_ready=candidate in ready and candidate not in outside.keys() - chosen.keys(),
            )
            for candidate in sorted(ready | ({used} if used is not None else set()))
        ]  # fmt: skip
        rows.sort(key=lambda row: _descending((row["choosing"]["value"] or {}).get("m"), row["number"]))
        self.rows["prediction"] = rows
        return _layer(
            rows, seen, outside=outside.keys() - chosen.keys(),
            unmeasured=sum(value is None for _, value in chosen.values()), broken=broken,
        )  # fmt: skip

    def _row1(
        self, candidate: str, attempt: Attempt | None, value: dict[str, Any] | None, count: int, *,
        is_used: bool, is_ready: bool,
    ) -> dict[str, Any]:  # fmt: skip
        """1층의 줄. is_ready가 거짓이면 지금 쓰는 것이라 보일 뿐 할 일이 없다."""
        gates, replacement = self._gates1(candidate, value)
        stage = _stage(gates)
        if is_used:
            stage = "in_use"
        elif stage in ("confirmed", "accepted") and self._lost("targets"):
            # 지금 쓰는 것인지 모른다.
            stage = None
        elif stage == "accepted" and (replacement is None or not replacement["passed"]):
            stage = "waiting"
        period = None if value is None else {
            "what": "the last trading days of the open period",
            **{key: value[key] for key in ("first_day", "last_day", "day_count")},
        }  # fmt: skip
        return {
            "name": "unknown attempt" if attempt is None else f"attempt {attempt.number}",
            "candidate_id": candidate,
            "number": None if attempt is None else attempt.number,
            "proposed_by": None if attempt is None else attempt.proposed_by,
            "stage": stage,
            "gates": gates,
            "next_gate": _next_gate(gates) if is_ready else None,
            "replacement": replacement,
            "choosing": {
                "value": None if value is None else {"m": value["m"], "sharpe": value["sharpe"]},
                "period": period,
                "trial_count": count,
                "note": "not measured: the attempt has no saved values of the first gate" if value is None else _INFLATED,
            },
        }

    def _portfolios(self) -> dict[str, Any] | None:
        if self.confirmed2 is None:
            return None
        found, broken = [], 0
        for record in self.confirmed2:
            if not record.is_counted:
                continue
            candidate, portfolio = record.candidate_id, record.portfolio
            name = str(portfolio.get("name"))
            if type(portfolio.get("trial_count")) is not int or portfolio["trial_count"] < 0:
                broken += 1
                self.broken2.add(name)
                continue
            gates = [
                _gate("choosing", "passed"),
                *_judge_confirmation(record, PORTFOLIO_CRITERIA.version),
                *self._locked_gates(candidate, 2, PORTFOLIO_CRITERIA),
            ]
            accepted = _is_accepted(gates)
            place, trial = self._place(name, candidate)
            stage = _stage(gates)
            if place in ("trying", "in_use"):
                stage = place
            elif trial["status"] == "failed":
                stage = "failed"
            elif stage in ("confirmed", "accepted") and trial["status"] is None:
                stage = None
            elif accepted and place == "waiting":
                stage = "waiting"
            tested = [item for item in self.tests or () if item.experiment_id == candidate]
            day = _korean_day(record.started_at)
            if accepted and tested:
                day = str((tested[-1].measures or {}).get("judged_on") or _korean_day(tested[-1].started_at))
            row = {
                "name": name,
                "candidate_id": candidate,
                "number": None,
                "proposed_by": None,
                "stage": stage,
                "gates": [*gates, trial],
                "next_gate": _next_gate([*gates, trial]),
                "choosing": {
                    "value": None,
                    "period": None,
                    "trial_count": portfolio.get("trial_count"),
                    "note": "the values of the first gate are not saved for layer 2",
                },
            }
            found.append(((not accepted, day, name), row))
        rows = [row for _, row in sorted(found, key=lambda item: item[0])]
        rows += self._unconfirmed_in_use(rows)
        self.rows["portfolio"] = rows
        self._broken_records("portfolio_confirmations", broken)
        return _layer(rows, {row["candidate_id"] for row in rows}, unmeasured=None, broken=broken)

    def _unconfirmed_in_use(self, rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """지금 쓰는데 확인한 기록이 없는 전략(처음의 세 전략)의 줄. 할 일은 없다."""
        allocation = (self.paper_file or {}).get("allocation") or {}
        found = []
        for name in sorted((allocation.get("weights") or {}).keys() - self.broken2):
            status = self._running(name, allocation)["status"]
            stages = [row["stage"] for row in rows if row["name"] == name]
            if "in_use" in stages or "trying" in stages or (stages and status is None):
                continue
            later = ("confirmation", "stress", "locked_test", "cost", "trial")
            found.append({
                "name": name, "candidate_id": None, "number": None, "proposed_by": None,
                "stage": "trying" if status == "trying" else "in_use",
                "gates": [_gate("choosing", "not_yet", ["not_measured"]), *(_gate(gate, "not_yet") for gate in later)],
                "next_gate": None,
                "choosing": {
                    "value": None, "period": None, "trial_count": None,
                    "note": "not measured: this strategy has no confirmation record",
                },
            })  # fmt: skip
        return found

    def _place(self, name: str, candidate: str) -> tuple[str | None, dict[str, Any]]:
        """탐색 자리에서 이 후보가 있는 곳(waiting, trying, in_use, 없으면 None)과 252거래일의 관문."""
        if self.slot is None:
            return None, _gate("trial", None)
        exploration = self.slot.running.exploration
        line = None if exploration is None else exploration.lines.get(name)
        if line is not None and line.review_id == candidate:
            if self.slot.running.trial == name:
                return "trying", _gate("trial", "not_yet", ["not_finished"])
            return "in_use", _gate("trial", "passed")
        if any(item.name == name and item.line.review_id == candidate for item in self.slot.queue):
            return "waiting", _gate("trial", "not_yet")
        last = self.slot.last_event(name, "queued", "removed", "untested", "dropped", "withdrawn")
        if last is not None and last.kind != "queued":
            return None, _gate("trial", "failed", [last.kind])
        return None, _gate("trial", "not_yet")

    def _policies(self) -> dict[str, Any] | None:
        if self.allocations is None:
            return None
        chosen: dict[tuple[str, str, str], tuple[Attempt, dict[str, Any], AllocationSetting]] = {}
        broken, count = self.allocations.broken_count, len(self.allocations.numbers)
        paper = ((self.paper_file or {}).get("allocation") or {}).get("trial")
        used: tuple[str, str, str] | None = None
        for number in self.allocations.numbers:
            attempt = self.allocations.read(number)
            if not isinstance(attempt, Attempt) or attempt.status is not AttemptStatus.SUCCEEDED:
                continue
            try:
                _, setting, source = self.trials[number]
                value = _policy_choosing(attempt.result or {}, setting.rule, count)
                _require_sendable(value)
            except Exception:  # noqa: BLE001 - 깨진 기록 하나가 나머지를 막지 않게 한다
                broken += 1
                continue
            key = (setting.id, source, attempt.settings_id)
            if number == paper:
                used = key
            # 값이 있는 가장 늦은 번호의 것이다. 좋은 쪽을 고르지 않는다.
            if value["t"] is not None or key not in chosen or chosen[key][1]["t"] is None:
                chosen[key] = (attempt, value, setting)
        self._broken_records("allocations", broken)
        # 같은 설정을 다시 돌려도, 그 가운데 하나를 쓰고 있으면 그 후보가 지금 쓰는 것이다.
        found = [(*item, paper if key == used else None) for key, item in chosen.items()]
        learned = [item for item in found if item[2].rule == "grpo"]
        rows = [self._row3(*item, count=count) for item in learned]
        rows.sort(key=lambda row: _descending(row["choosing"]["value"]["rules_t"], row["number"]))
        tested = {
            row["number"] for row in rows if row["gates"][1]["failed_conditions"] or row["gates"][1]["status"] == "passed"
        }
        self.rows["policy"] = rows
        unmeasured = sum(value["t"] is None for _, value, *_ in learned)
        # 배우지 않는 규칙은 견줄 대상이 달라(현금과 지수) 줄을 따로 세운다(EngineAgents.md 18.3).
        simple = [self._row3(*item, count=count) for item in found if item[2].rule != "grpo"]
        simple.sort(key=lambda row: _descending(row["choosing"]["value"]["cash_t"], row["number"]))
        return _layer(rows, tested, key="number", unmeasured=unmeasured, broken=broken) | {
            "simple_rules": [row for place, row in enumerate(simple) if place < SHOWN_CANDIDATES or row["stage"] == "in_use"]
        }

    def _row3(
        self, attempt: Attempt, value: Mapping[str, Any], setting: AllocationSetting, used: int | None, *, count: int
    ) -> dict[str, Any]:
        gate, _ = self._policy_gate(attempt.number)
        first = _gate("choosing", "passed")
        if setting.rule == "grpo" and value["t"] is None:
            first = _gate("choosing", "not_yet", ["not_measured"])
        elif setting.rule == "grpo" and value["t"] <= 0:
            first = _gate("choosing", "failed", ["rules"])
        gates = [first, gate]
        stages = {"passed": "accepted", "not_needed": "accepted", "failed": "failed", "not_yet": "chosen"}
        stage = stages.get(gate["status"])
        if self._lost("targets"):
            # 지금 쓰는 것인지 모른다.
            stage = None
        elif used is not None:
            stage = "in_use"
        return {
            "name": f"allocation attempt {attempt.number}",
            "candidate_id": setting.id,
            "number": attempt.number,
            "proposed_by": attempt.proposed_by,
            "stage": stage,
            "gates": gates,
            # 단순한 규칙을 이기지 못했거나 재지 않은 정책은 잠근 시험으로 가지 않는다.
            "next_gate": _next_gate(gates) if first["status"] == "passed" else None,
            "in_use_number": used,
            "choosing": {
                "value": value["value"],
                "period": value["period"],
                "trial_count": count,
                "note": _INFLATED if value["t"] is not None else "not measured: the attempt has no saved differences",
            },
        }

    # 남은 자리

    def _slots(self) -> dict[str, Any]:
        locked = None
        if self.tests is not None and self.settings is not None:
            used = sum(item.quarter == self.quarter for item in self.tests)
            limit = self.settings.holdout_limit
            locked = {
                "used": len(self.tests), "quarter_used": used, "quarter_left": max(0, limit - used), "quarter_limit": limit,
            }  # fmt: skip
        return {
            "prediction_confirmations": self._confirmation_slots(self.confirmed, CRITERIA, chance_of_luck, 2),
            "portfolio_confirmations": self._confirmation_slots(
                self.confirmed2, PORTFOLIO_CRITERIA, portfolio_chance_of_luck, 5
            ),
            "locked_tests": locked,
        }

    def _confirmation_slots(
        self,
        records: Sequence[ConfirmationAttempt] | None,
        criteria: AcceptanceCriteria,
        chance: Callable[[int, int], tuple[float, float]],
        gate: int,
    ) -> dict[str, Any] | None:
        if records is None:
            return None
        counted = [item for item in records if item.is_counted]
        used = sum(item.quarter == self.quarter for item in counted)
        total_left = max(0, criteria.confirmations_total - len(counted))
        return {
            "used": len(counted),
            "quarter_used": used,
            "quarter_left": min(total_left, max(0, criteria.confirmations_per_quarter - used)),
            "quarter_limit": criteria.confirmations_per_quarter,
            "total_left": total_left,
            "total_limit": criteria.confirmations_total,
            "chance_any_luck_passed": [round(value, 4) for value in chance(len(counted), criteria.version)],
            "chance_up_to_gate": gate,
        }

    # 할 일

    def _has_locked_slot(self) -> bool:
        locked = self._slots()["locked_tests"]
        return locked is not None and locked["quarter_left"] > 0

    def _next1(self) -> dict[str, Any] | None:
        if self.predictions is None or self.settings is None or self.confirmed is None or self._lost("journal"):
            return None
        rows = self.rows["prediction"]
        return self._use_prediction(rows) or self._lock_prediction(rows) or self._confirm_prediction(rows)

    def _use_prediction(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
        """합격한 1층을 쓰는 일. 이미 자격이 있는 것을 쓰고 있으면 없다. 줄은 고르기의 m의 차례다."""
        if any(row["stage"] == "in_use" and _may_replace(row) for row in rows):
            return None
        for row in rows:
            if row["stage"] == "accepted" and _may_replace(row):
                why = self._cannot_use(row, self.confirmed)
                if why is None:
                    return _action("prediction", "use_prediction", row["name"], [], guide="Deploy.md 13.7.4")
                self._block("prediction", "use_prediction", row["name"], why)
        return None

    def _lock_prediction(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
        for row in rows:
            if row["next_gate"] != "locked_test" or self.confirmed2 is None:
                continue
            why = self._cannot_use(row, self.confirmed) or (None if self._has_reference() else "no_reference")
            if why is None and not self._has_returns(self.sources.prediction_confirmations, row["candidate_id"]):
                why = "no_returns"
            if why is None and not self._has_locked_slot():
                why = "no_room"
            if why is not None:
                self._block("prediction", "locked_test", row["name"], why)
                continue
            command = (
                f"holdout-prediction MODEL_{row['number']} --incumbent MODEL_33 --settings SETTINGS_FILE "
                "--data-dir DATA_DIR --journal-dir JOURNAL_DIR --confirmation-dir LAYER1_CONFIRMATION_DIR "
                "--portfolio-confirmation-dir LAYER2_CONFIRMATION_DIR --holdout-dir HOLDOUT_DIR"
            )
            return _action(
                "prediction", "locked_test", row["name"], [command + self._new_ledger(self.tests)], uses="locked_tests"
            )
        return None

    def _confirm_prediction(self, rows: Sequence[Mapping[str, Any]]) -> dict[str, Any] | None:
        for row in rows:
            if row["next_gate"] != "confirmation":
                continue
            why = self._cannot_use(row, None) or (None if self._has_reference() else "no_reference")
            if why is None and self._slots()["prediction_confirmations"]["quarter_left"] < 1:
                why = "no_room"
            if why is not None:
                self._block("prediction", "confirm", row["name"], why)
                continue
            command = (
                f"confirm MODEL_{row['number']} --incumbent MODEL_33 --settings SETTINGS_FILE --data-dir DATA_DIR "
                "--journal-dir JOURNAL_DIR --confirmation-dir LAYER1_CONFIRMATION_DIR"
            )
            if self.confirmed2 is not None and self.tests is not None:
                # 두 장부를 모두 읽을 수 있을 때만 강화학습의 표시를 함께 새로 한다.
                command += " --portfolio-confirmation-dir LAYER2_CONFIRMATION_DIR --holdout-dir HOLDOUT_DIR"
            command += self._new_ledger(self.confirmed)
            commands = [_save_model(DEFAULT_REFERENCE), _save_model(row["number"]), command]
            return _action("prediction", "confirm", row["name"], commands, uses="prediction_confirmations")
        return None

    def _has_reference(self) -> bool:
        """시도 33이 있고 지금 연구 설정의 것이면 참. 1층의 두 명령이 그 모델을 함께 받는다."""
        assert self.journal is not None and self.settings is not None
        found = self.journal.read(DEFAULT_REFERENCE) if DEFAULT_REFERENCE in self.journal.numbers else None
        return isinstance(found, Attempt) and found.settings_id == self.settings.id

    def _cannot_use(self, row: Mapping[str, Any], records: Sequence[ConfirmationAttempt] | None) -> str | None:
        """이 1층 후보로 일할 수 없는 까닭: 시도 기록에 없거나, 시도나 확인이 다른 연구 설정의 것이다."""
        assert self.journal is not None and self.settings is not None
        if row["number"] is None:
            return "no_attempt"
        attempt = self.journal.read(row["number"])
        used = {item.settings_id for item in records or () if item.candidate_id == row["candidate_id"]}
        used |= {attempt.settings_id} if isinstance(attempt, Attempt) else set()
        return None if used <= {self.settings.id} else "other_settings"

    @staticmethod
    def _has_returns(folder: object, candidate: str) -> bool:
        """관문 5가 쓸 확인 구간의 날마다의 수익 파일이 있으면 참. 볼 수 없는 폴더는 장부를 읽을 때 걸러졌다."""
        return returns_file(ConfirmationLedger(folder), candidate).is_file()  # type: ignore[arg-type]

    @staticmethod
    def _new_ledger(records: Sequence[object] | None) -> str:
        return "" if records else " --new-ledger"

    def _next2(self) -> dict[str, Any] | None:
        number = self.sources.allocation_trial
        if self.slot is None or self.portfolios is None or self._stops("journal") or self._stops("allocations"):
            return None
        rows = self.rows["portfolio"]
        places = f"--journal-dir JOURNAL_DIR --allocation {number} --allocation-dir ALLOCATION_DIR --targets-dir TARGETS_DIR"
        return (
            self._record_locked(self.slot, rows, places)
            or self._explore(self.slot, rows, places)
            or self._lock_portfolio(rows, places)
        )

    def _stops(self, name: str) -> bool:
        """그 기록의 시도 가운데 깨진 것이 있어, 그것을 읽는 명령이 멈추면 참. 고르기의 값만 깨진 것은 멈추지 않는다."""
        reader = self.journal if name == "journal" else self.allocations
        return reader is None or reader.broken_count > 0

    def _record_locked(
        self, slot: ExplorationSlot, rows: Sequence[Mapping[str, Any]], places: str
    ) -> dict[str, Any] | None:
        """잠근 시험의 결과가 장부에 있는데 탐색 자리에 옮겨지지 않은 후보. 같은 명령이 다시 재지 않고 옮기기만 한다."""
        for row in rows:
            status = {gate["name"]: gate["status"] for gate in row["gates"]}
            tests = [item for item in self.tests or () if item.experiment_id == row["candidate_id"]]
            if not tests or (status["confirmation"], status["stress"]) != ("passed", "passed"):
                continue
            if slot.last_event(row["name"], "accepted", "rejected") is not None:
                continue
            if not tests[0].is_finished and self.now - tests[0].started_at < _DEAD_AFTER:
                self._block("portfolio", "record_locked_test", row["name"], "not_finished")
                continue
            command = _holdout_portfolio("MODEL_DIR", row["candidate_id"], places)
            return _action("portfolio", "record_locked_test", row["name"], [command])
        return None

    def _explore(self, slot: ExplorationSlot, rows: Sequence[Mapping[str, Any]], places: str) -> dict[str, Any] | None:
        trial = slot.running.trial
        if trial is not None:
            if slot.rejection(trial) is not None:
                return _action("portfolio", "withdraw_trial", trial, [f"exploration withdraw --reason REASON {places}"])
            is_due = self._is_due(slot)
            if is_due is None:
                self._block("portfolio", "settle_trial", trial, "no_days")
            return _action("portfolio", "settle_trial", trial, [f"exploration settle {places}"]) if is_due else None
        if not slot.waiting or slot.waiting[0].line.is_before_locked_test:
            return None
        command = (
            f"exploration enter {places} --settings SETTINGS_FILE --data-dir DATA_DIR "
            "--confirmation-dir LAYER2_CONFIRMATION_DIR --market-holidays MARKET_HOLIDAYS_FILE"
        )
        return _action("portfolio", "enter_trial", slot.waiting[0].name, [command])

    def _lock_portfolio(self, rows: Sequence[Mapping[str, Any]], places: str) -> dict[str, Any] | None:
        if self.settings is None or self.confirmed is None:
            return None
        for row in rows:
            if row["next_gate"] != "locked_test":
                continue
            record = next(item for item in self.confirmed2 or () if item.candidate_id == row["candidate_id"])
            model, why = self._model_for(record)
            if why is None and not self._has_locked_slot():
                why = "no_room"
            if model is None or why is not None:
                self._block("portfolio", "locked_test", row["name"], why or "no_attempt")
                continue
            command = _holdout_portfolio(f"MODEL_{model}", row["candidate_id"], places) + self._new_ledger(self.tests)
            return _action("portfolio", "locked_test", row["name"], [_save_model(model), command], uses="locked_tests")
        return None

    def _model_for(self, record: PortfolioConfirmationAttempt) -> tuple[int | None, str | None]:
        """2층의 잠근 시험에 줄 예측의 시도 번호(9.18). 운용의 예측이 1층 확인을 지났으면 그것, 아니면 확인한 예측이다.

        시험할 수 없으면 번호 대신 까닭이다.
        """
        assert self.journal is not None and self.allocations is not None and self.settings is not None
        if self.sources.allocation_trial not in self.trials:
            return None, "no_attempt"
        portfolio = record.portfolio
        try:
            own = PortfolioChoice.from_document(portfolio["choice"])
            choice, uses_forecast = own.resolved(), own.build(1).uses_forecast
        except Exception:  # noqa: BLE001 - 이 후보의 전략을 지금 규칙으로 풀 수 없다
            return None, "rules_changed"
        if not is_same_strategy(portfolio, choice):
            return None, "rules_changed"
        running, wanted, source = self.trials[self.sources.allocation_trial][2], record.portfolio["predictions"], record
        passed = {
            item.candidate_id for item in self.confirmed or () if item.passed and item.criteria_version == CRITERIA.version
        }
        if running != wanted and running in passed:
            # 예측을 쓰는 후보면 새 예측으로 다시 보기를 지난 것만 시험한다.
            reviews = self._passed_reviews(running, choice)
            if not reviews and uses_forecast:
                return None, "needs_review"
            wanted, source = running, reviews[-1] if uses_forecast else record
        if source.settings_id != self.settings.id or record.settings_id != self.settings.id:
            return None, "other_settings"
        if not self._has_returns(self.sources.portfolio_confirmations, source.candidate_id):
            return None, "no_returns"
        numbers = [
            number
            for number in self.journal.numbers
            if isinstance(found := self.journal.read(number), Attempt)
            and found.experiment_id == wanted
            and found.settings_id == self.settings.id
            and found.status is AttemptStatus.SUCCEEDED
        ]
        return (numbers[0], None) if numbers else (None, "no_attempt")

    def _is_due(self, slot: ExplorationSlot) -> bool | None:
        """지금 정하면 60일이나 252일의 판단이 나는지. 이 후보의 날들이 없으면 None. 아무것도 고치지 않는다."""
        if self.targets is None:
            return None
        accounts = self._file("exploration_days", self.sources.targets, lambda path: AccountDaysBook(path).read())
        if accounts is None:
            return None
        try:
            return slot.settle(accounts) is not slot
        except ValueError:
            # 앞 후보의 날들이다. 이 후보의 목표가 아직 나오지 않았다.
            return None

    def _next3(self) -> dict[str, Any] | None:
        folder = self.sources.prediction_confirmations
        if self.policies is None or self.settings is None or self.confirmed is None:
            return None
        if self._stops("journal") or self._lost("allocations"):
            return None
        try:
            require_trade_gate(folder, now=self.now)
            is_open = True
        except TrainingNotAllowed:
            is_open = False
        assert self.allocations is not None
        fresh = None
        for row in self.rows["policy"]:
            attempt = self.trials[row["number"]][0]
            gate, test = self._policy_gate(row["number"])
            deploys = gate["status"] == "passed" and test is not None and not (test[1] / "deploy" / DEPLOY_FILE).exists()
            if not deploys and row["next_gate"] != "two_period_test":
                continue
            action = "deploy_policy" if deploys else "two_period_test"
            why = "other_settings" if attempt.settings_id != self.settings.id else None if is_open else "no_trade_gate"
            if deploys and why is None:
                assert test is not None
                rounds = f"--seed-count {test[2]['seed_count']} --rounds {test[2]['rounds']['chosen']}"
                return _action("policy", action, row["name"], [f"deploy-policy {_policy_places(test[0])} {rounds}"])
            if why is not None:
                self._block("policy", action, row["name"], why)
            elif self._lost("policy_tests"):
                # 짝을 모르는 시험이 이 후보의 것이면 잠근 시험의 자리를 한 번 더 쓰게 된다. unreadable로 드러난다.
                continue
            elif not self._has_locked_slot():
                self._block("policy", action, row["name"], "no_room")
            elif fresh is None:
                fresh = _action(
                    "policy", action, row["name"], [f"policy-test {_policy_places(row['number'])}"], uses="locked_tests"
                )
        return fresh


def _read_settings(path: Path) -> ResearchSettings:
    return ResearchSettings.from_json(path.read_text(encoding="utf-8"))


def _read_holdout(path: Path) -> tuple[HoldoutAttempt, ...]:
    # 상한은 읽기에 쓰지 않으므로 아무 값이나 준다.
    return HoldoutLedger(path, limit=1).attempts()


def _target_files(path: Path) -> list[Path]:
    return sorted(item for item in path.glob("*.json") if _TARGETS_FILE.fullmatch(item.name))


def _require_sendable(value: object) -> None:
    """JSON 응답으로 보낼 수 없는 값(NaN, Infinity, 짝 없는 유니코드 글자)이 있으면 ValueError."""
    json.dumps(value, ensure_ascii=False, allow_nan=False).encode()


def _require_id(value: object) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("an ID must be a non-empty str")
    _require_sendable(value)


def _is_usable(attempt: Attempt) -> bool:
    """1층의 시도에서 이 자료가 쓰는 칸의 형식이 맞으면 참."""
    try:
        _require_id(attempt.experiment_id)
        _require_id(attempt.settings_id)
        confirmation_candidate([attempt.experiment_id])
        _is_candidate(attempt)
    except Exception:  # noqa: BLE001 - 무엇이 틀렸든 깨진 기록이다
        return False
    return isinstance(attempt.experiment, Mapping)


def _require_open_returns(path: Path) -> None:
    """수익 폴더가 있는데 안의 파일을 볼 수 없으면 OSError. 이름만 읽을 수 있는 권한(444)도 걸러진다."""
    try:
        # Path는 끝의 점을 지우므로 글로 잇는다. 점을 찾으려면 폴더에 들어갈 수 있어야 한다.
        os.stat(f"{path}/returns/.")
    except FileNotFoundError:
        pass


def _read_confirmations(path: Path) -> tuple[ConfirmationAttempt, ...]:
    _require_open_returns(path)
    return ConfirmationLedger(path).attempts()


def _read_portfolio_confirmations(path: Path) -> tuple[PortfolioConfirmationAttempt, ...]:
    _require_open_returns(path)
    records = ConfirmationLedger(path, record=PortfolioConfirmationAttempt).attempts()
    for item in records:
        _require_id(item.portfolio["name"])
        _require_id(item.portfolio["predictions"])
    return records


def _read_targets(path: Path) -> dict[str, Any]:
    document = json.loads(path.read_text(encoding="utf-8"))
    _check_targets(document)
    return document


def _check_targets(document: Mapping[str, Any]) -> None:
    """이 자료가 쓰는 칸의 형식을 본다. 틀리면 ValueError, KeyError, TypeError, AttributeError 가운데 하나다."""
    for key in ("day", "attempt", "experiment_id", "chosen_by"):
        document[key]
    if (document["chosen_by"] == "none") is not (document["experiment_id"] is None):
        raise ValueError("the targets do not say which attempt made them")
    date.fromisoformat(document["day"])
    if document["experiment_id"] is not None:
        _require_id(document["experiment_id"])
        confirmation_candidate([document["experiment_id"]])
        if type(document["attempt"]) is not int:
            raise ValueError("the targets do not say which attempt made them")
    if not isinstance(document.get("full_history"), dict | None):
        raise ValueError("the full history of the targets is broken")
    allocation = document.get("allocation")
    if allocation is not None:
        if type(allocation["trial"]) is not int or not isinstance(allocation["weights"], dict):
            raise ValueError("the allocation of the targets is broken")
        _require_id(allocation["rule"])
        _check_choices(allocation)
    _require_sendable(document)


def _check_choices(allocation: Mapping[str, Any]) -> None:
    if "rule_setting" in allocation:
        if not isinstance(allocation["rule_setting"], Mapping):
            raise ValueError("the setting of the third layer is broken")
        if allocation["rule_setting"].get("rule") != allocation["rule"]:
            raise ValueError("the setting of the third layer is of another rule")
        if allocation["rule_setting"].get("predictions") is not None:
            _require_id(allocation["rule_setting"]["predictions"])
    trial = (allocation.get("exploration") or {}).get("trial")
    if trial is not None:
        _require_id(trial)
    if "choices" not in allocation:
        return
    if not allocation["weights"].keys() <= _bundle_portfolios(allocation["choices"]).keys():
        raise ValueError("the targets do not say the choice of every portfolio")
    if trial is not None and trial in _bundle_portfolios(allocation["choices_without_trial"]):
        raise ValueError("the bundle without the tested candidate has it")


def _bundle_portfolios(choices: Mapping[str, Any]) -> dict[str, BundlePortfolio | None]:
    """AllocationSetting.choices의 값에서 만든다."""
    found: dict[str, BundlePortfolio | None] = {}
    for name, item in choices.items():
        _require_id(item["strategy"])
        if item["candidate_id"] is not None:
            _require_id(item["candidate_id"])
        if not isinstance(item["parameters"], Mapping) or not isinstance(item["settings"], Mapping):
            raise ValueError(f"the choice of {name} is broken")
        found[name] = BundlePortfolio(**{key: item[key] for key in ("strategy", "parameters", "settings", "candidate_id")})
    return found


def _is_record_of(record: PortfolioConfirmationAttempt, name: str, item: BundlePortfolio) -> bool:
    """이 포트폴리오의 확인이면 참. 후보 ID가 있으면 그 기록만, 없으면 이름과 관계없이 같은 전략의 기록이다."""
    if item.candidate_id is not None:
        return record.candidate_id == item.candidate_id
    resolved = record.portfolio.get("resolved")
    return resolved == item.resolved if isinstance(resolved, Mapping) else record.portfolio["name"] == name


def _is_readable(record: PortfolioConfirmationAttempt) -> bool:
    """2층의 자격에 쓰는 칸을 읽을 수 있으면 참."""
    count = record.portfolio.get("trial_count")
    try:
        _uses_forecast(record)
    except Exception:  # noqa: BLE001 - 무엇이 틀렸든 깨진 기록이다
        return False
    return type(count) is int and count >= 0 and isinstance(record.portfolio.get("resolved"), Mapping)


def _uses_forecast(record: PortfolioConfirmationAttempt) -> bool:
    return PortfolioChoice.from_document(record.portfolio["choice"]).build(1).uses_forecast


def _confirmations_before[T: ConfirmationAttempt](records: tuple[T, ...] | None, day: date) -> tuple[T, ...] | None:
    """장부에 끝난 때가 없어, 시작한 다음 날에 끝난 것으로 본다."""
    if records is None:
        return None
    return tuple(
        item if _korean_date(item.started_at) + _DEAD_AFTER < day else replace(item, passed=None, gates=None, error=None)
        for item in records
        if _korean_date(item.started_at) < day
    )


def _unfinished(test: HoldoutAttempt) -> HoldoutAttempt:
    return replace(test, passed=None, metrics=None, error=None, measures=None)


def _has_day[T](read: Callable[[T], date], record: T) -> bool:
    try:
        read(record)
    except ValueError:
        return False
    return True


def _finished_on(document: Mapping[str, Any]) -> date:
    """두 구간 시험이 끝난 한국 날짜. 읽을 수 없으면 ValueError."""
    try:
        moment = require_aware(datetime.fromisoformat(document["finished_at"]), "finished_at")
        return _korean_date(moment)
    except (KeyError, TypeError, OverflowError) as error:
        raise ValueError(f"finished_at cannot be read: {error!r}") from error


def _judged_on(test: HoldoutAttempt) -> date:
    """잠근 시험을 판정한 한국 날짜. 읽을 수 없으면 ValueError.

    그 칸을 적지 않는 기록(끝나지 않음, 오류, 정책 시험, 옛 평가)은 시작한 다음 날로 본다.
    """
    measures = test.measures or {}
    found = measures.get("judged_on")
    started = _korean_date(test.started_at)
    if found is None and "layer" not in measures:
        return started + _DEAD_AFTER
    if not isinstance(found, str):
        raise ValueError(f"judged_on must be a day, got {found!r}")
    # 시작보다 이른 날은 있을 수 없다.
    return max(date.fromisoformat(found), started)


def _bundle(file: Mapping[str, Any]) -> tuple[object, ...]:
    allocation = file.get("allocation") or {}
    return file["experiment_id"], allocation.get("trial"), tuple(sorted(allocation.get("weights") or ()))


def _korean_date(moment: datetime) -> date:
    return moment.astimezone(Market.KR.timezone).date()


def _korean_day(moment: datetime) -> str:
    return _korean_date(moment).isoformat()


def _is_candidate(attempt: Attempt) -> bool:
    """1층의 후보가 될 수 있는 시도: 성공한 실험 하나이고 2020년 앞의 날을 쓰지 않았다."""
    return (
        attempt.status is AttemptStatus.SUCCEEDED
        and not (attempt.members or attempt.is_portfolio_trial or attempt.is_allocation_trial)
        and attempt.early_data is None
    )


def _read_choosing(document: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if document is None:
        return None
    found = {key: document[key] for key in ("m", "sharpe", "first_day", "last_day", "day_count")}
    if any(isinstance(found[key], bool) or not isinstance(found[key], int | float) for key in ("m", "sharpe", "day_count")):
        raise ValueError("the values of the first gate must be numbers")
    for key in ("first_day", "last_day"):
        date.fromisoformat(found[key])
    _require_sendable(found)
    return found


def _choosing_failures(value: Mapping[str, Any]) -> list[str]:
    checks = (
        ("validation_days", value["day_count"] >= CRITERIA.min_validation_days),
        ("sharpe", value["sharpe"] > 0),
        ("m", value["m"] >= CRITERIA.choosing_m),
    )
    return [name for name, ok in checks if not ok]


def _policy_choosing(result: Mapping[str, Any], rule: str, count: int) -> dict[str, Any]:
    """3층의 고르기의 값과 차례를 정하는 t값(EngineAgents.md 18.3). 저장된 값만 쓰고, 없으면 None이다."""
    allocation = result["allocation"]
    view = _allocation_validation(result, count) or {}
    if rule == "grpo":
        # 두 규칙과의 날마다 보상 차이 가운데 t값이 작은 쪽을 저장해 둔다(5.5).
        measured = excess_t(allocation.get("mean_excess"), allocation.get("excess_error"))
        harder = allocation.get("excess_rule")
        if harder not in _SIMPLE_RULES and not (harder is None and measured is None):
            raise ValueError("the harder rule must be one of the simple rules")
        own: dict[str, Any] = {"rules_t": measured, "harder_rule": harder}
    else:
        net = allocation.get("net_return") or {}
        measured = excess_t(net.get("mean"), net.get("error"))
        # 지수와의 차이를 저장하기 전의 시도는 None이다.
        index = allocation.get("index_excess") or {}
        own = {"cash_t": measured, "index_t": excess_t(index.get("mean"), index.get("error"))}
    return {
        "t": measured,
        "value": own | {key: view.get(key) for key in ("reward", "net_return")},
        "period": {
            "what": "the test periods of the allocation attempt",
            "first_day": view.get("start"), "last_day": view.get("end"), "day_count": view.get("day_count"),
        },
    }  # fmt: skip


def _gate(name: str, status: str | None, failed: Iterable[str] = ()) -> dict[str, Any]:
    return {"name": name, "status": status, "failed_conditions": list(failed)}


def _names(value: object) -> list[str]:
    """조건의 이름만 남긴다. 이름의 모양이 아닌 것(값이 든 글)은 내보내지 않는다."""
    if not isinstance(value, list):
        return []
    return [item if isinstance(item, str) and _CONDITION.fullmatch(item) else "unknown" for item in value]


def _judge_confirmation(record: ConfirmationAttempt | None, version: int) -> Gates:
    """관문 2와 3. 장부의 passed가 참일 때만 둘 다 지난 것이다."""
    waiting = _gate("stress", "not_yet")
    if record is None:
        return [_gate("confirmation", "not_yet"), waiting]
    if not record.is_finished:
        return [_gate("confirmation", "not_yet", ["not_finished"]), waiting]
    if record.error is not None:
        return [_gate("confirmation", "failed", ["error"]), waiting]
    if record.criteria_version != version:
        return [_gate("confirmation", "failed", ["old_criteria"]), waiting]
    if record.passed:
        return [_gate("confirmation", "passed"), _gate("stress", "passed")]
    gates = record.gates if isinstance(record.gates, Mapping) else {}
    names = _names(gates.get("failed_conditions"))
    own = [name for name in names if name != "stress"]
    stressed = _gate("stress", "failed", ["stress"]) if "stress" in names else _gate("stress", "passed")
    if gates.get("held"):
        return [_gate("confirmation", "held", own), stressed]
    if own or "stress" not in names:
        return [_gate("confirmation", "failed", own), stressed]
    return [_gate("confirmation", "passed"), stressed]


def _judge_locked(test: HoldoutAttempt, layer: int, version: int) -> Gates:
    """잠근 시험 하나의 관문 4와 5. trade_gate의 합격과 같은 조건이다."""
    waiting = _gate("cost", "not_yet")
    if not test.is_finished:
        return [_gate("locked_test", "not_yet", ["not_finished"]), waiting]
    if test.error is not None:
        return [_gate("locked_test", "failed", ["error"]), waiting]
    measures = test.measures or {}
    if type(measures.get("layer")) is not int or measures["layer"] != layer or "failed_conditions" not in measures:
        return [_gate("locked_test", "failed", ["older_evaluation"]), waiting]
    if type(measures.get("criteria_version")) is not int or measures["criteria_version"] != version:
        return [_gate("locked_test", "failed", ["old_criteria"]), waiting]
    names = _names(measures["failed_conditions"])
    if not test.passed:
        return [_gate("locked_test", "failed", names), waiting]
    cost = measures.get("cost")
    passed = isinstance(cost, Mapping) and cost.get("passed") is True and measures["failed_conditions"] == []
    return [_gate("locked_test", "passed"), _gate("cost", "passed") if passed else _gate("cost", "failed", names or ["cost"])]


def _is_accepted(gates: Gates) -> bool:
    """관문 2부터 5까지 모두 지났으면 참. 고르기의 값은 확인 앞의 것이라 합격에 들지 않는다."""
    return all(gate["status"] == "passed" for gate in gates if gate["name"] in _LAYER1_GATES[1:])


def _stage(gates: Gates) -> str | None:
    """탐색 자리와 지금의 묶음을 보기 앞의 단계."""
    status = {gate["name"]: gate["status"] for gate in gates}
    if any(status[name] in ("failed", "held") for name in _LAYER1_GATES[1:]):
        return "failed"
    if status["confirmation"] != "passed":
        # 확인 없이 장부에 끝나지 않은 시험만 있는 것도 여기에 든다.
        return "chosen"
    if None in (status["locked_test"], status["cost"]):
        return None
    return "accepted" if _is_accepted(gates) else "confirmed"


def _next_gate(gates: Gates) -> str | None:
    """앞에서부터 아직 보지 않은 첫 관문. 떨어졌거나, 시작한 것이 끝나지 않았거나, 모르면 None."""
    later = [gate for gate in gates if gate["name"] != "choosing" and gate["status"] != "passed"]
    if not later or any(gate["status"] in ("failed", "held") for gate in later):
        return None
    first = later[0]
    return first["name"] if first["status"] == "not_yet" and not first["failed_conditions"] else None


def _layer(
    rows: list[dict[str, Any]], seen: set[Any], *, key: str = "candidate_id", outside: Iterable[Any] = (),
    unmeasured: int | None, broken: int,
) -> dict[str, Any]:  # fmt: skip
    """차례대로 놓인 줄에서 앞의 SHOWN_CANDIDATES개와 확인이나 시험을 한 것, 지금 쓰는 것. outside는 세지 않는다."""
    chosen = [row[key] for row in rows if row["gates"][0]["status"] == "passed" and row[key] not in outside]
    shown = {*chosen[:SHOWN_CANDIDATES], *seen}
    return {
        "candidates": [row for row in rows if row[key] in shown or row["stage"] == "in_use"],
        "chosen_count": len(chosen),
        "unmeasured_count": unmeasured,
        "broken_count": broken,
    }


def _descending(value: float | None, number: int | None) -> tuple[bool, float, int]:
    return value is None, -(value or 0.0), number or 0


def _may_replace(row: Mapping[str, Any]) -> bool:
    return row["replacement"] is not None and row["replacement"]["passed"]


def _policy_places(number: int) -> str:
    return (
        f"{number} --journal-dir JOURNAL_DIR --settings SETTINGS_FILE --allocation-dir ALLOCATION_DIR "
        "--data-dir DATA_DIR --holdout-dir HOLDOUT_DIR --trade-gate-dir LAYER1_CONFIRMATION_DIR "
        f"--policy-dir POLICY_DIR --early-start {FULL_HISTORY_FIRST_DAY}"
    )


def _holdout_portfolio(model: str, candidate: str, places: str) -> str:
    return (
        f"holdout-portfolio {model} {candidate} {places} --settings SETTINGS_FILE --data-dir DATA_DIR "
        "--confirmation-dir LAYER2_CONFIRMATION_DIR --layer1-dir LAYER1_CONFIRMATION_DIR --holdout-dir HOLDOUT_DIR"
    )


def _save_model(number: int) -> str:
    return f"save-model {number} MODEL_{number} --settings SETTINGS_FILE --data-dir DATA_DIR --journal-dir JOURNAL_DIR"


def _action(
    layer: str, action: str, name: str, commands: Sequence[str], *, guide: str | None = None, uses: str | None = None
) -> dict[str, Any]:
    words = {word for command in commands for word in command.split()}
    places = {word: _PLACES[word] for word in _PLACES if word in words}
    places |= {
        word: f"the saved model folder of attempt {found.group(1)}; skip its save-model when the folder is already made"
        for word in sorted(words)
        if (found := _MODEL_PLACE.fullmatch(word))
    }
    return {
        "layer": layer,
        "action": action,
        "name": name,
        "commands": [f"python -m roboframework.experiments {command}" for command in commands],
        "fill_in": places,
        "guide": guide,
        "uses": uses,
    }
