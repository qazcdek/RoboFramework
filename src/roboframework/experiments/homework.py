"""자기개선 숙제: 계획 파일, 주마다의 기록, 숙제 정하기와 실행, 주 요약, 4주 점검.

@doc: knowledge/semantic/design/ExperimentsHomework.md#11-역할-나누기
"""

import dataclasses
import hashlib
import json
import math
import os
import re
import statistics
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, cast

from roboframework.backtest import MissingIndexError, ResearchSettings
from roboframework.features import Feature, PartChoice, PartKind, StockFeature, Target, find_part
from roboframework.market import Market, require_aware
from roboframework.models import (
    DeviceError,
    Experiment,
    PastAlpha,
    alpha_catalog,
    fundamentals_catalog,
    new_data_catalog,
    propose_alphas,
    propose_variants,
    experiment_from_json,
    experiment_to_json,
    read_experiment,
)
from roboframework.storage.files import StorageError, write_atomically

from .journal import AttemptStatus, ExperimentJournal, Proposal
from .screening import ScreeningJournal, ScreeningRequest, experiment_keys, judge

PLAN_FORMAT = "roboframework.homework-plan"
_FORMAT_VERSION = 1
_PROPOSED_BY = "homework"
# 회차 이름: 주 회차 <주>나 예약 회차 <주>-B<n>(n은 1부터).
_ROUND = re.compile(r"(\d{4}-W\d{2})(?:-B([1-9]\d*))?")
_PLAN_KEYS = {
    "format",
    "format_version",
    "revision",
    "weekly",
    "screening",
    "variants",
    "schedule",
    "budget",
    "review_weeks",
}
_SOURCES = ("public_list", "variation")
# 계열 검사가 겹침을 재려고 받는 것의 이름: 그 주의 바탕 실험의 통계량.
_BASE_REFERENCE = "base"
_FAMILY_KEYS = {"family", "alphas", "sources", "level", "make_pairs", "references"}
_FAMILY_NAME = re.compile(r"[a-z][a-z0-9_]*")
_KINDS = ("hyperparameter", "features", "training", "architecture")
_WIDTHS = ("small", "wide")
_MAX_LEVEL = 4
# 다시 뽑아도 칸을 채우지 못하면 비운다(설계 6.3).
_MAX_TRIES = 100
# 쓰지 못한 칸 1의 후보를 이어 쓰는 주 수(설계 5.4).
_CARRY_WEEKS = 4
_PUBLIC_LIST_LEFT = 10
# 알파 칸이 약한 알파 풀에서 한꺼번에 더하는 알파의 수(권장 최대 5개, E730).
_POOL_BATCH = 5

type Document = dict[str, Any]


# ── 계획 파일 ────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, kw_only=True)
class HomeworkPlan:
    """숙제의 계획 파일 하나의 판. 값은 JSON 그대로 담고 만들 때 검사한다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#3-숙제의-계획-파일
    """

    revision: int
    weekly: Mapping[str, int]
    screening: Mapping[str, Any]
    variants: Mapping[str, Any]
    schedule: Mapping[str, str]
    budget: Mapping[str, float]
    review_weeks: int

    def __post_init__(self) -> None:
        _require_count(self.revision, "revision", minimum=1)
        weekly = _require_keys(self.weekly, {"screenings", "variants", "alpha_slots"}, "weekly")
        for name in ("screenings", "variants", "alpha_slots"):
            _require_count(weekly[name], f"weekly.{name}", minimum=0)
        if weekly["alpha_slots"] > weekly["variants"]:
            raise ValueError("weekly.alpha_slots must not be more than weekly.variants")
        # pool_batch는 나중에 더한 값이라 없으면 기본값으로 채운다.
        given = dict(_require_mapping(self.screening, "screening"))
        given.setdefault("pool_batch", _POOL_BATCH)
        object.__setattr__(self, "screening", given)
        # families는 계열 검사를 켤 때만 둔다. 없는 계획 파일은 앞과 같은 글로 남는다.
        families = given.pop("families", None)
        screening = _require_keys(
            given,
            {"alphas", "sources", "target", "make_pairs", "explore_rate", "level", "pool_batch"},
            "screening",
        )
        if families is not None:
            _require_families(families)
            given["families"] = families
        _require_count(screening["pool_batch"], "screening.pool_batch", minimum=1)
        _require_count(screening["alphas"], "screening.alphas", minimum=1)
        _require_ratios(screening["sources"], _SOURCES, "screening.sources")
        target = screening["target"]
        if not (isinstance(target, Mapping) and set(target) == {"name", "params"}):
            raise ValueError("screening.target must have name and params")
        if not isinstance(screening["make_pairs"], bool):
            raise ValueError("screening.make_pairs must be true or false")
        _require_rate(screening["explore_rate"], "screening.explore_rate")
        level = _require_count(screening["level"], "screening.level", minimum=1)
        if level > _MAX_LEVEL:
            raise ValueError(f"screening.level must be at most {_MAX_LEVEL}, got {level}")
        variants = _require_keys(
            self.variants, {"width", "kinds", "architectures", "fallback"}, "variants"
        )
        if variants["width"] not in _WIDTHS:
            raise ValueError(f"variants.width must be one of {_WIDTHS}")
        _require_ratios(variants["kinds"], _KINDS, "variants.kinds")
        if not isinstance(variants["architectures"], list | tuple) or not all(
            isinstance(name, str) for name in variants["architectures"]
        ):
            raise ValueError("variants.architectures must be a list of names")
        if variants["fallback"] is not None and not isinstance(variants["fallback"], str):
            raise ValueError("variants.fallback must be a path or null")
        schedule = _require_keys(
            self.schedule, {"weekday", "start", "end_weekday", "end"}, "schedule"
        )
        for name in ("weekday", "end_weekday"):
            if schedule[name] not in _WEEKDAYS:
                raise ValueError(f"schedule.{name} must be a weekday name")
        for name in ("start", "end"):
            if not (isinstance(schedule[name], str) and re.fullmatch(r"\d{2}:\d{2}", schedule[name])):
                raise ValueError(f"schedule.{name} must be HH:MM")
        budget = _require_keys(self.budget, {"max_hours", "workers", "max_memory_gb"}, "budget")
        for name in ("max_hours", "max_memory_gb"):
            value = budget[name]
            if isinstance(value, bool) or not isinstance(value, int | float) or value <= 0:
                raise ValueError(f"budget.{name} must be a positive number")
        _require_count(budget["workers"], "budget.workers", minimum=1)
        _require_count(self.review_weeks, "review_weeks", minimum=1)
        for name in ("weekly", "screening", "variants", "schedule", "budget"):
            object.__setattr__(self, name, MappingProxyType(json.loads(json.dumps(getattr(self, name)))))

    @property
    def families(self) -> tuple[Mapping[str, Any], ...]:
        """계열 검사의 설정. 계획에 없으면 비어 있다."""
        return tuple(self.screening.get("families", ()))

    @property
    def target(self) -> PartChoice:
        """검사의 예측 대상."""
        target = self.screening["target"]
        return PartChoice(target["name"], dict(target["params"]))

    def to_document(self) -> Document:
        """계획 파일의 JSON 값."""
        return {
            "format": PLAN_FORMAT,
            "format_version": _FORMAT_VERSION,
            "revision": self.revision,
            **{
                name: json.loads(json.dumps(dict(getattr(self, name))))
                for name in ("weekly", "screening", "variants", "schedule", "budget")
            },
            "review_weeks": self.review_weeks,
        }

    def to_json(self) -> str:
        """계획 파일의 글."""
        return json.dumps(self.to_document(), ensure_ascii=False, indent=2) + "\n"

    @classmethod
    def from_document(cls, document: object) -> "HomeworkPlan":
        """JSON 값에서 만든다. 모르는 키, 빠진 키, 틀린 값이면 ValueError."""
        if not isinstance(document, Mapping) or set(document) != _PLAN_KEYS:
            keys = sorted(document) if isinstance(document, Mapping) else document
            raise ValueError(f"a homework plan must have keys {sorted(_PLAN_KEYS)}, got {keys}")
        if (document["format"], document["format_version"]) != (PLAN_FORMAT, _FORMAT_VERSION):
            raise ValueError(f"unknown format {document['format']!r} {document['format_version']!r}")
        try:
            return cls(**{name: document[name] for name in _PLAN_KEYS - {"format", "format_version"}})
        except (TypeError, KeyError) as error:
            raise ValueError(str(error)) from error

    @classmethod
    def from_json(cls, text: str) -> "HomeworkPlan":
        """계획 파일의 글에서 만든다."""
        try:
            document = json.loads(text)
        except json.JSONDecodeError as error:
            raise ValueError(f"a homework plan must be JSON: {error}") from error
        return cls.from_document(document)

    def changed(self, **changes: Any) -> "HomeworkPlan":
        """다음 판으로, 준 묶음의 값만 바꾼 계획. 묶음은 위의 이름이고 값은 고칠 키만 담는다."""
        document = self.to_document()
        for group, values in changes.items():
            if isinstance(document[group], dict):
                document[group] = {**document[group], **values}
            else:
                document[group] = values
        document["revision"] = self.revision + 1
        return HomeworkPlan.from_document(document)


_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")


# ── 주와 씨앗 ────────────────────────────────────────────────────────────


def week_of(moment: datetime) -> str:
    """한국 날짜의 ISO 주(예: 2027-W03).

    @doc: knowledge/semantic/design/ExperimentsHomework.md#2-한-주의-흐름
    """
    day = require_aware(moment, "moment").astimezone(Market.KR.timezone).date()
    year, number, _ = day.isocalendar()
    return f"{year}-W{number:02d}"


def round_key(name: str) -> tuple[str, int]:
    """회차의 순서: (주, n). 주 회차는 n이 0이라 그 주의 예약 회차보다 앞이다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#21-예약-회차
    """
    found = _ROUND.fullmatch(_require_week(name))
    assert found is not None
    return found.group(1), int(found.group(2) or 0)


def is_booked(name: str) -> bool:
    """예약 회차(<주>-B<n>)인지.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#21-예약-회차
    """
    return round_key(name)[1] > 0


def week_seed(revision: int, week: str) -> int:
    """주의 씨앗: SHA-256("<계획의 판>:<주 ID>")의 앞 16자리.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#63-고르는-순서와-씨앗
    """
    return _seed(f"{revision}:{_require_week(week)}")


def slot_seed(seed: int, slot: int | str) -> int:
    """칸마다(또는 "screening")의 씨앗: SHA-256("<주의 씨앗>:<칸>")의 앞 16자리.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#63-고르는-순서와-씨앗
    """
    return _seed(f"{seed}:{slot}")


def _seed(text: str) -> int:
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:16], 16)


# ── 후보 만들기(models)를 부르는 자리 ──────────────────────────────────


class Proposers(Protocol):
    """숙제가 부르는 후보 만들기. 기본은 roboframework.models의 함수다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#11-역할-나누기
    """

    def alpha_catalog(self) -> Sequence[Any]: ...

    def family_catalog(self, family: str) -> Sequence[Any]: ...

    def propose_alphas(self, catalog: Sequence[Any], screened_keys: frozenset[str], past_alphas: Sequence[Any], **options: Any) -> Sequence[Any]: ...

    def past_alpha(self, choice: PartChoice, t: float) -> Any: ...

    def propose_variants(self, base: Experiment, **options: Any) -> Sequence[Any]: ...


class ModelProposers:
    """roboframework.models가 만든 후보 만들기를 그대로 부른다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#11-역할-나누기
    """

    def alpha_catalog(self) -> Sequence[Any]:
        """공개 알파 목록을 옮긴 카탈로그."""
        return alpha_catalog()

    def family_catalog(self, family: str) -> Sequence[Any]:
        """계열의 카탈로그: new_data(시세 밖의 자료), fundamentals(분기 재무). 모르는 계열이면 ValueError."""
        catalogs = {"new_data": new_data_catalog, "fundamentals": fundamentals_catalog}
        if family not in catalogs:
            raise ValueError(f"unknown alpha family {family!r}; known: {sorted(catalogs)}")
        return catalogs[family]()

    def propose_alphas(
        self, catalog: Sequence[Any], screened_keys: frozenset[str], past_alphas: Sequence[Any], **options: Any
    ) -> Sequence[Any]:
        """설계 5절의 알파 후보."""
        return propose_alphas(catalog, screened_keys, past_alphas, **options)

    def past_alpha(self, choice: PartChoice, t: float) -> Any:
        """지난 검사에서 잰 알파와 그 예측력의 깎은 t값."""
        return PastAlpha(choice=choice, t=t)

    def propose_variants(self, base: Experiment, **options: Any) -> Sequence[Any]:
        """설계 6절의 모델 변형."""
        return propose_variants(base, **options)


# ── 기록 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True, kw_only=True)
class HomeworkWeek:
    """한 주의 숙제 기록: 정한 할 일, 할 일마다의 진행, 요약.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#7-숙제의-기록
    """

    week: str
    tasks: Document
    progress: Mapping[str, Document]
    summary: Document | None

    def status(self, task_id: str) -> str:
        """할 일의 상태. 적힌 것이 없으면 pending이다."""
        return self.progress.get(task_id, {}).get("status", "pending")


class HomeworkBook:
    """homework/ 폴더: 계획의 판, 주마다의 기록, 점검 보고. 지우는 기능은 없다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#7-숙제의-기록
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._directory = Path(directory)

    @property
    def directory(self) -> Path:
        """homework/ 폴더."""
        return self._directory

    def revisions(self) -> tuple[int, ...]:
        """남은 계획의 판. 작은 것부터다."""
        folder = self._directory / "plans"
        if not folder.exists():
            return ()
        return tuple(sorted(int(path.stem) for path in folder.glob("*.json") if path.stem.isdecimal()))

    def plan(self, revision: int | None = None) -> HomeworkPlan:
        """계획의 판. 주지 않으면 가장 큰 판이다. 없으면 ValueError."""
        revisions = self.revisions()
        if not revisions:
            raise ValueError(f"no homework plan in {self._directory / 'plans'}; give a plan file first")
        chosen = revisions[-1] if revision is None else revision
        path = self._directory / "plans" / f"{chosen}.json"
        if not path.exists():
            raise ValueError(f"no homework plan revision {chosen}")
        try:
            return HomeworkPlan.from_json(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise StorageError(f"cannot read {path}: {error!r}") from error

    def save_plan(self, plan: HomeworkPlan) -> None:
        """새 판을 남긴다. 판은 지금의 가장 큰 판보다 하나 커야 한다(처음은 1)."""
        if not isinstance(plan, HomeworkPlan):
            raise TypeError(f"plan must be HomeworkPlan, got {type(plan).__name__}")
        expected = (self.revisions() or (0,))[-1] + 1
        if plan.revision != expected:
            raise ValueError(f"the next plan revision must be {expected}, got {plan.revision}")
        path = self._directory / "plans" / f"{plan.revision}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = plan.to_json()
        write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))

    def begin_week(self, week: str, tasks: Mapping[str, Any]) -> None:
        """돌리기 전에 그 주의 할 일을 적는다. 이미 있으면 ValueError."""
        folder = self._week_folder(week)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "tasks.json"
        if path.exists():
            raise ValueError(f"homework of {week} is already planned")
        _write(path, {"format_version": _FORMAT_VERSION, **tasks})

    def update(self, week: str, task_id: str, **fields: Any) -> None:
        """할 일 하나의 진행을 고친다. 준 값만 바꾼다."""
        current = dict(self.week(week).progress)
        current[task_id] = {**current.get(task_id, {}), **fields}
        _write(
            self._week_folder(week) / "progress.json",
            {"format_version": _FORMAT_VERSION, "tasks": current},
        )

    def save_summary(self, week: str, summary: Mapping[str, Any]) -> None:
        """주 요약을 쓴다. 다시 쓰면 바꾼다(기록에서 다시 계산한 값이다)."""
        _write(self._week_folder(week) / "summary.json", {"format_version": _FORMAT_VERSION, **summary})

    def week(self, week: str) -> HomeworkWeek:
        """그 주의 기록. 정하지 않은 주면 ValueError."""
        folder = self._week_folder(week)
        if not (folder / "tasks.json").exists():
            raise ValueError(f"homework of {week} is not planned")
        tasks = _read(folder / "tasks.json")
        progress = _read(folder / "progress.json")["tasks"] if (folder / "progress.json").exists() else {}
        summary = _read(folder / "summary.json") if (folder / "summary.json").exists() else None
        return HomeworkWeek(week=week, tasks=tasks, progress=MappingProxyType(progress), summary=summary)

    def weeks(self) -> tuple[str, ...]:
        """정한 주. 이른 주부터다."""
        folder = self._directory / "weeks"
        if not folder.exists():
            return ()
        return tuple(
            sorted(
                (
                    path.name
                    for path in folder.iterdir()
                    if (path / "tasks.json").exists() and _ROUND.fullmatch(path.name)
                ),
                key=round_key,
            )
        )

    def save_review(self, week: str, review: Mapping[str, Any]) -> None:
        """점검 보고를 남긴다. 이름은 점검한 마지막 주다."""
        if is_booked(week):
            raise ValueError(f"a review is named by a week, not a booked round, got {week!r}")
        path = self._directory / "reviews" / f"{_require_week(week)}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        _write(path, {"format_version": _FORMAT_VERSION, **review})

    def reviews(self) -> tuple[Document, ...]:
        """점검 보고들. 이른 것부터다."""
        folder = self._directory / "reviews"
        if not folder.exists():
            return ()
        return tuple(_read(path) for path in sorted(folder.glob("*.json")))

    def accept(self, revision: int) -> HomeworkPlan:
        """점검 보고가 낸 계획의 안 가운데 그 판을 사람이 확인해 새 판으로 남긴다."""
        for review in reversed(self.reviews()):
            proposed = review.get("proposed_plan")
            if proposed is not None and proposed["revision"] == revision:
                plan = HomeworkPlan.from_document(proposed)
                self.save_plan(plan)
                return plan
        raise ValueError(f"no review proposes plan revision {revision}")

    def _week_folder(self, week: str) -> Path:
        return self._directory / "weeks" / _require_week(week)


# ── 숙제 정하기 ──────────────────────────────────────────────────────────


def reason_of(week: str, task_id: str, why: str) -> str:
    """제안과 검사의 이유. 주와 할 일의 이름이 들어 다시 켜도 그 기록을 찾는다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#4-시도-세기와-홀드아웃
    """
    return f"homework {week} {task_id}: {why}"


def plan_week(
    plan: HomeworkPlan,
    *,
    journal: ExperimentJournal,
    screenings: ScreeningJournal,
    settings: ResearchSettings,
    week: str,
    quarter: str,
    proposers: Proposers | None = None,
) -> Document:
    """이번 주 숙제를 정한다. 돌리기 전에 부르고, 결과를 HomeworkBook.begin_week에 넘긴다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#2-한-주의-흐름
    """
    proposers = proposers or ModelProposers()
    seed = week_seed(plan.revision, week)
    base = choose_base(plan, journal=journal, settings=settings, quarter=quarter)
    tasks: list[Document] = []
    catalog = proposers.alpha_catalog()
    for number in range(1, plan.weekly["screenings"] + 1):
        alphas_seed = slot_seed(seed, "screening" if number == 1 else f"screening-{number}")
        # 시세 밖의 입력을 읽는 알파는 계열 검사의 것이라 여기서 바꾸지 않는다(자동 변형을 끔).
        past, overlaps = _past_alphas(screenings, proposers, lambda choice: not _external_inputs(choice))
        proposed = proposers.propose_alphas(
            catalog,
            screenings.screened_keys(),
            past,
            count=plan.screening["alphas"],
            sources=dict(plan.screening["sources"]),
            # 단계 4는 숙제가 만들지 않고 3의 방법으로 계속한다(설계 9.3).
            level=min(plan.screening["level"], _MAX_LEVEL - 1),
            horizon_days=_horizon(plan),
            seed=alphas_seed,
            overlaps=overlaps,
            answer_days=_answer_days(plan),
        )
        request = ScreeningRequest(
            alphas=tuple(item.choice for item in proposed),
            target=plan.target,
            make_pairs=plan.screening["make_pairs"],
        )
        tasks.append(
            {
                "id": f"screening-{number}",
                "kind": "screening",
                "request": request.to_document(),
                "alphas": [_alpha_document(item) for item in proposed],
                "level": plan.screening["level"],
                "seed": alphas_seed,
            }
        )
    tasks.extend(_family_tasks(plan, base, screenings, proposers, seed))
    known = _tried(journal)
    for slot in range(1, plan.weekly["variants"] + 1):
        if slot <= plan.weekly["alpha_slots"]:
            tasks.append(
                {"id": f"variant-{slot}", "kind": "alpha", "seed": slot_seed(seed, slot), "decided_after": "screening"}
            )
            continue
        task = _variant_task(plan, base, slot, slot_seed(seed, slot), known, proposers)
        if task.get("experiment") is not None:
            known.add(experiment_from_json(json.dumps(task["experiment"])).id)
        tasks.append(task)
    return {
        "week": week,
        "plan_revision": plan.revision,
        "seed": seed,
        "quarter": quarter,
        "settings_id": settings.id,
        "base": base,
        "counts": {"attempts": journal.count(), "tested": screenings.tested_count()},
        "tasks": tasks,
    }


def _family_tasks(
    plan: HomeworkPlan,
    base: Document,
    screenings: ScreeningJournal,
    proposers: Proposers,
    seed: int,
) -> list[Document]:
    """계열 검사의 할 일. 계열마다 그 계열의 카탈로그와 단계로 후보를 만들고, 서로의 알파와 바탕
    실험의 통계량을 겹침만 잴 알파로 준다. 낼 알파가 없으면 건너뛸 할 일로 남긴다.
    """
    tasks: list[Document] = []
    chosen: dict[str, list[Document]] = {}
    for family in plan.families:
        name = family["family"]
        catalog = proposers.family_catalog(name)
        inputs = {input_name for item in catalog for input_name in _external_inputs(item.choice)}
        past: list[Any] = []
        overlaps: dict[frozenset[str], float] = {}
        if family["sources"]["variation"] > 0:
            # 이 계열의 입력을 읽는 지난 식만 이 계열의 바탕이다.
            past, overlaps = _past_alphas(
                screenings, proposers, lambda choice, inputs=inputs: bool(inputs & set(_external_inputs(choice)))
            )
        family_seed = slot_seed(seed, f"screening-{name}")
        proposed = proposers.propose_alphas(
            catalog,
            screenings.screened_keys(),
            past,
            count=family["alphas"],
            sources=dict(family["sources"]),
            level=min(family["level"], _MAX_LEVEL - 1),
            horizon_days=_horizon(plan),
            seed=family_seed,
            overlaps=overlaps,
            answer_days=_answer_days(plan),
        )
        task: Document = {
            "id": f"screening-{name}",
            "kind": "screening",
            "family": name,
            "request": None,
            "alphas": [_alpha_document(item) for item in proposed],
            "level": family["level"],
            "seed": family_seed,
            "references": [],
        }
        if proposed:
            request = ScreeningRequest(
                alphas=tuple(item.choice for item in proposed),
                target=plan.target,
                make_pairs=family["make_pairs"],
            )
            task["request"] = request.to_document()
            chosen[name] = list(request.to_document()["alphas"])  # type: ignore[arg-type]
        else:
            task["skip_reason"] = f"the {name} catalog has no alpha left to screen"
        tasks.append(task)
    experiment = experiment_from_json(json.dumps(base["experiment"]))
    stock = [
        {"name": choice.name, "params": dict(choice.params)}
        for choice in experiment.computed_features
        if isinstance(find_part(PartKind.FEATURE, choice.name), StockFeature)
    ]
    for task, family in zip(tasks, plan.families, strict=True):
        for name in family["references"]:
            task["references"].extend(stock if name == _BASE_REFERENCE else chosen.get(name, []))
    return tasks


def _external_inputs(choice: PartChoice) -> tuple[str, ...]:
    part = cast(Feature, find_part(PartKind.FEATURE, choice.name))
    return tuple(part.external_inputs(choice.params))


def choose_base(
    plan: HomeworkPlan, *, journal: ExperimentJournal, settings: ResearchSettings, quarter: str
) -> Document:
    """바탕: 지금 분기의 1위 실험(합친 시도는 건너뜀). 순위가 비면 계획의 fallback.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#61-바탕
    """
    for attempt in journal.ranking(settings.id, quarter).attempts:
        if attempt.members or attempt.is_portfolio_trial:
            continue
        return {
            "experiment": dict(attempt.experiment),
            "experiment_id": attempt.experiment_id,
            "number": attempt.number,
            "adjusted_sharpe": attempt.adjusted_sharpe,
        }
    fallback = plan.variants["fallback"]
    if fallback is None:
        raise ValueError("the ranking is empty and the plan has no fallback experiment")
    experiment = read_experiment(fallback)
    return {
        "experiment": json.loads(experiment_to_json(experiment)),
        "experiment_id": experiment.id,
        "number": None,
        "adjusted_sharpe": None,
    }


def _variant_task(
    plan: HomeworkPlan,
    base: Document,
    slot: int,
    seed: int,
    known: set[str],
    proposers: Proposers,
) -> Document:
    experiment = experiment_from_json(json.dumps(base["experiment"]))
    proposed = proposers.propose_variants(
        experiment,
        count=1,
        width=plan.variants["width"],
        kinds=dict(plan.variants["kinds"]),
        architectures=tuple(plan.variants["architectures"]),
        extra_features=(),
        seed=seed,
        known_ids=frozenset(known),
    )
    task: Document = {"id": f"variant-{slot}", "kind": "variant", "seed": seed}
    if not proposed:
        return task | {"experiment": None, "skip_reason": f"no variant in {_MAX_TRIES} tries"}
    variant = proposed[0]
    return task | {
        "experiment": json.loads(experiment_to_json(variant.experiment)),
        "variant_kind": variant.kind,
        "width": variant.width,
        "change": _plain(variant.change),
        "tries": variant.tries,
    }


# ── 숙제 실행 ────────────────────────────────────────────────────────────


def run_week(
    runner: Any,
    book: HomeworkBook,
    week: str,
    *,
    journal: ExperimentJournal,
    screenings: ScreeningJournal,
    clock: Callable[[], datetime],
    should_stop: Callable[[], bool] = lambda: False,
    proposers: Proposers | None = None,
    ends_at: datetime | None = None,
) -> HomeworkWeek:
    """정한 할 일을 차례로 돌린다. 멈춘 뒤 다시 부르면 끝나지 않은 것부터 한다.

    주 회차는 주가 지나면, 예약 회차는 ends_at(서비스가 정한 끝)이 지나면 남은 할 일을 건너뛴다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#10-실행
    """
    proposers = proposers or ModelProposers()
    recorded = book.week(week)
    plan = book.plan(recorded.tasks["plan_revision"])
    limit = timedelta(hours=float(plan.budget["max_hours"]))
    booked = is_booked(week)
    for task in recorded.tasks["tasks"]:
        task_id = task["id"]
        current = book.week(week)
        status = current.status(task_id)
        if status in ("done", "failed", "skipped"):
            continue
        if booked:
            if ends_at is not None and clock() >= ends_at:
                book.update(week, task_id, status="skipped", reason="the booking is over")
                continue
        elif week_of(clock()) != week:
            book.update(week, task_id, status="skipped", reason="the week is over")
            continue
        if _spent(current) >= limit:
            book.update(week, task_id, status="skipped", reason="the weekly time budget is used up")
            continue
        if should_stop():
            break
        retries = current.progress.get(task_id, {}).get("retries", 0)
        if status == "running":
            found = _find_record(task, current, week, journal, screenings)
            if found is not None and found.status is AttemptStatus.SUCCEEDED:
                book.update(week, task_id, status="done", number=found.number)
                _after_screening(book, week, task, found.number, plan, screenings, clock)
                continue
            if retries >= 1:
                book.update(week, task_id, status="failed", reason="it stopped twice")
                continue
            retries += 1
        try:
            _run_task(
                runner, book, week, task, plan, journal, screenings, clock, proposers, retries
            )
        except (DeviceError, MissingIndexError, ValueError) as error:
            # 실행기가 시도로 적기 전에 거부한 것이다. 세지 않고 할 일만 실패로 둔다.
            book.update(week, task_id, status="failed", error=f"{type(error).__name__}: {error}")
    book.save_summary(week, summarize_week(book, week, journal=journal, screenings=screenings))
    return book.week(week)


def _run_task(
    runner: Any,
    book: HomeworkBook,
    week: str,
    task: Document,
    plan: HomeworkPlan,
    journal: ExperimentJournal,
    screenings: ScreeningJournal,
    clock: Callable[[], datetime],
    proposers: Proposers,
    retries: int,
) -> None:
    task_id = task["id"]
    started = clock()
    if task["kind"] == "screening":
        if task["request"] is None:
            book.update(week, task_id, status="skipped", reason=task.get("skip_reason"))
            return
        book.update(
            week, task_id, status="running", started_at=_iso(started), retries=retries,
            tested_before=screenings.tested_count(),
        )
        request = ScreeningRequest.from_document(task["request"])
        # 계열 검사만 겹침을 잴 알파를 넘긴다. 다른 검사는 앞과 같은 부름이다.
        given = {}
        if task.get("references"):
            given["references"] = tuple(
                PartChoice(item["name"], dict(item["params"])) for item in task["references"]
            )
        attempt = runner.screen(
            request,
            reason=reason_of(week, task_id, "alpha screening"),
            proposed_by=_PROPOSED_BY,
            **given,
        )
        finished = clock()
        status = "done" if attempt.status is AttemptStatus.SUCCEEDED else "failed"
        book.update(
            week, task_id, status=status, number=attempt.number, finished_at=_iso(finished),
            seconds=(finished - started).total_seconds(), error=attempt.error,
        )
        if status == "done":
            _after_screening(book, week, task, attempt.number, plan, screenings, clock)
        return
    decided = _decide_experiment(book, week, task, plan, journal, screenings, proposers)
    if decided is None:
        return
    experiment, why, fields = decided
    book.update(week, task_id, status="running", started_at=_iso(started), retries=retries, **fields)
    base = book.week(week).tasks["base"]
    attempt = runner.run(
        Proposal(
            experiment=experiment,
            reason=reason_of(week, task_id, why),
            proposed_by=_PROPOSED_BY,
            parent=base["experiment_id"],
        )
    )
    finished = clock()
    book.update(
        week, task_id,
        status="done" if attempt.status is AttemptStatus.SUCCEEDED else "failed",
        number=attempt.number, finished_at=_iso(finished),
        seconds=(finished - started).total_seconds(), error=attempt.error,
    )


def _decide_experiment(
    book: HomeworkBook,
    week: str,
    task: Document,
    plan: HomeworkPlan,
    journal: ExperimentJournal,
    screenings: ScreeningJournal,
    proposers: Proposers,
) -> tuple[Experiment, str, Document] | None:
    """칸의 실험. 칸 1은 검사 뒤에 5.4대로 고르고 진행에 적는다. 못 만들면 건너뛴다."""
    recorded = book.week(week)
    task_id = task["id"]
    progress = recorded.progress.get(task_id, {})
    if progress.get("experiment") is not None:
        why = progress.get("why", task.get("kind", "variant"))
        return experiment_from_json(json.dumps(progress["experiment"])), why, {}
    if task["kind"] == "variant":
        if task.get("experiment") is None:
            book.update(week, task_id, status="skipped", reason=task.get("skip_reason"))
            return None
        why = f"{task['variant_kind']} ({task['width']}): {json.dumps(task['change'], ensure_ascii=False, sort_keys=True)}"
        return experiment_from_json(json.dumps(task["experiment"])), why, {}
    base = experiment_from_json(json.dumps(recorded.tasks["base"]["experiment"]))
    known = _tried(journal)
    pooled, explored = alpha_candidates(book, week, screenings, base=base)
    batch = plan.screening["pool_batch"]
    for source, candidates in (("pool", pooled), ("explored", explored)):
        experiment, chosen = base, []
        for candidate in candidates:
            if len(chosen) >= batch:
                break
            added = _with_alpha(experiment, candidate)
            if added is not None:
                experiment, chosen = added, [*chosen, candidate]
        if not chosen or experiment.id in known:
            continue
        why = f"alphas from the {source}: {', '.join(item['name'] for item in chosen)}"
        fields = {
            "experiment": json.loads(experiment_to_json(experiment)),
            "why": why,
            "alphas": chosen,
            "alpha_source": source,
        }
        return experiment, why, fields
    # 넣을 알파가 없으면 칸 1은 모델 변형이 된다.
    variant = _variant_task(plan, recorded.tasks["base"], int(task_id.split("-")[1]), task["seed"], known, proposers)
    if variant.get("experiment") is None:
        book.update(week, task_id, status="skipped", reason=variant.get("skip_reason"))
        return None
    why = f"{variant['variant_kind']} ({variant['width']}): {json.dumps(variant['change'], ensure_ascii=False, sort_keys=True)}"
    fields = {
        "experiment": variant["experiment"],
        "why": why,
        "variant_kind": variant["variant_kind"],
        "width": variant["width"],
        "change": variant["change"],
    }
    return experiment_from_json(json.dumps(variant["experiment"])), why, fields


def alpha_candidates(
    book: HomeworkBook, week: str, screenings: ScreeningJournal, *, base: Experiment | None = None
) -> tuple[list[Document], list[Document]]:
    """칸 1에 쓸 알파: 약한 알파 풀에서 아직 실험에 넣지 않은 것과, 이번 주와 앞 3주의 검사에서
    탐색으로 고른 것.

    풀의 것은 바탕 실험의 통계량과의 겹침(그 검사의 값의 순위 상관의 최대 절댓값, 모르면 0)이
    작은 순서, 같으면 판정의 t값의 크기가 큰 순서다. 이미 실험에 넣은 것은 뺀다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#54-검사-뒤-실험에-넣는-규칙
    """
    used = _used_alpha_keys(book)
    columns = set() if base is None else {_column(choice) for choice in base.computed_features}
    pooled = []
    for entry in screenings.pool():
        if entry["key"] in used:
            continue
        attempt = screenings.read(entry["screening"])
        choices = {_column(choice): choice for choice in ScreeningRequest.from_document(attempt.request).alphas}
        if not _usable(entry["name"], choices, attempt):
            continue
        candidate = _candidate(entry["name"], entry["key"], choices, attempt, "pool", abs(entry["t"] or 0.0))
        candidate["overlap"] = _overlap(attempt.result, entry["name"], columns)
        pooled.append(candidate)
    pooled.sort(key=lambda item: (item["overlap"], -item["t"], item["name"]))
    taken = {item["key"] for item in screenings.pool()}
    explored: list[Document] = []
    # 예약 회차도 앞선 회차다. 이 회차까지의 마지막 4개 주의 회차를 본다.
    earlier = [name for name in book.weeks() if round_key(name) <= round_key(week)]
    carried = sorted({round_key(name)[0] for name in earlier})[-_CARRY_WEEKS:]
    for item in [name for name in earlier if round_key(name)[0] in carried]:
        recorded = book.week(item)
        for task in recorded.tasks["tasks"]:
            if task["kind"] != "screening":
                continue
            progress = recorded.progress.get(task["id"], {})
            if progress.get("status") != "done" or "exploration" not in progress:
                continue
            attempt = screenings.read(progress["number"])
            choices = {_column(choice): choice for choice in ScreeningRequest.from_document(task["request"]).alphas}
            keys = {candidate["name"]: candidate["key"] for candidate in attempt.candidates}
            powers = {
                entry["name"]: abs(entry["t"] if entry["t"] is not None else entry["power_t"])
                for entry in judge(attempt.result, progress["exploration"]["tested_count"])
            }
            for name in progress["exploration"]["explored"]:
                if keys[name] in used or keys[name] in taken or not _usable(name, choices, attempt):
                    continue
                explored.append(_candidate(name, keys[name], choices, attempt, "explored", powers[name]))
                taken.add(keys[name])
    return pooled, explored


def _used_alpha_keys(book: HomeworkBook) -> set[str]:
    used = set()
    for item in book.weeks():
        for progress in book.week(item).progress.values():
            for candidate in progress.get("alphas", ()):
                used.add(candidate["key"])
            if "alpha" in progress:
                used.add(progress["alpha"]["key"])
    return used


def _overlap(result: Mapping[str, Any], name: str, columns: set[str]) -> float:
    values = [
        abs(item["value_correlation"])
        for item in result["comparisons"]
        if {item["first"], item["second"]} & {name} and ({item["first"], item["second"]} - {name}) & columns
    ]
    return max(values, default=0.0)


def _usable(name: str, choices: Mapping[str, PartChoice], attempt: Any) -> bool:
    candidate = next(item for item in attempt.result["candidates"] if item["name"] == name)
    if candidate["is_base"]:
        return False
    return name in choices or candidate["pair"] is not None


def _candidate(
    name: str, key: str, choices: Mapping[str, PartChoice], attempt: Any, source: str, t: float
) -> Document:
    candidate = next(item for item in attempt.result["candidates"] if item["name"] == name)
    if name in choices:
        choice = choices[name]
        part = {"name": choice.name, "params": dict(choice.params)}
    else:
        pair = candidate["pair"]
        part = {"pair": {"first": pair["first"], "second": pair["second"], "form": pair["form"]}}
    return {"name": name, "key": key, "source": source, "t": t, "part": part, "screening": attempt.number}


def _with_alpha(base: Experiment, candidate: Mapping[str, Any]) -> Experiment | None:
    """바탕 실험에 알파 하나를 더한 실험. 구조가 받지 못하거나 부모가 없으면 None."""
    part = candidate["part"]
    if "pair" in part:
        pair = part["pair"]
        columns = {_column(choice) for choice in base.computed_features}
        if pair["first"] not in columns or pair["second"] not in columns:
            return None
        choice = PartChoice("pair_deviation", {"first": pair["first"], "form": pair["form"], "second": pair["second"]})
    else:
        choice = PartChoice(part["name"], dict(part["params"]))
    try:
        return dataclasses.replace(base, features=(*base.features, choice))
    except ValueError:
        return None


def _after_screening(
    book: HomeworkBook,
    week: str,
    task: Document,
    number: int,
    plan: HomeworkPlan,
    screenings: ScreeningJournal,
    clock: Callable[[], datetime],
) -> None:
    if task["kind"] != "screening":
        return
    exploration = screenings.explore(number, plan.screening["explore_rate"], clock())
    book.update(week, task["id"], exploration=exploration)


def _find_record(
    task: Document,
    current: HomeworkWeek,
    week: str,
    journal: ExperimentJournal,
    screenings: ScreeningJournal,
) -> Any:
    """멈추는 동안 돌던 할 일의 기록. 이유에 주와 할 일의 이름이 들어 있다."""
    progress = current.progress.get(task["id"], {})
    prefix = reason_of(week, task["id"], "")
    if task["kind"] == "screening":
        found = [item for item in screenings.attempts() if item.reason.startswith(prefix)]
    else:
        found = [item for item in journal.attempts() if item.reason.startswith(prefix)]
    if progress.get("number") is not None:
        found = [item for item in found if item.number == progress["number"]] or found
    succeeded = [item for item in found if item.status is AttemptStatus.SUCCEEDED]
    return (succeeded or found or [None])[-1]


def _spent(week: HomeworkWeek) -> timedelta:
    return timedelta(seconds=sum(item.get("seconds") or 0 for item in week.progress.values()))


# ── 주 요약 ──────────────────────────────────────────────────────────────


def summarize_week(
    book: HomeworkBook, week: str, *, journal: ExperimentJournal, screenings: ScreeningJournal
) -> Document:
    """설계 8절의 주 요약. 기록에서 다시 계산한다.

    @doc: knowledge/semantic/design/ExperimentsHomework.md#8-결과-요약
    """
    recorded = book.week(week)
    tasks = recorded.tasks
    base = tasks["base"]
    screening_items = []
    experiments = []
    skipped = []
    compute = []
    for task in tasks["tasks"]:
        progress = recorded.progress.get(task["id"], {})
        status = progress.get("status", "pending")
        compute.append({"id": task["id"], "status": status, "seconds": progress.get("seconds"), "retries": progress.get("retries", 0)})
        if status in ("skipped", "pending", "failed"):
            skipped.append({"id": task["id"], "status": status, "reason": progress.get("reason") or progress.get("error")})
        if task["kind"] == "screening":
            screening_items.append(_screening_summary(task, progress, screenings))
        else:
            experiments.append(_experiment_summary(task, progress, base, journal, screenings))
    ranking_end = _top(journal, tasks["settings_id"], tasks["quarter"])
    start = {"number": base["number"], "adjusted_sharpe": base["adjusted_sharpe"]}
    numbers = {item["number"] for item in experiments if item.get("number") is not None}
    summary = {
        "week": week,
        "plan_revision": tasks["plan_revision"],
        "screening": screening_items,
        "experiments": experiments,
        "ranking": {
            "start": start,
            "end": ranking_end,
            "changed": ranking_end is not None and ranking_end["number"] != start["number"],
            "by_homework": ranking_end is not None and ranking_end["number"] in numbers,
        },
        "counts": {
            "attempts_added": journal.count() - tasks["counts"]["attempts"],
            "tested_added": screenings.tested_count() - tasks["counts"]["tested"],
            "attempts": journal.count(),
            "tested": screenings.tested_count(),
        },
        "compute": compute,
        "skipped": skipped,
    }
    summary["text"] = _summary_text(summary)
    return summary


def _screening_summary(task: Document, progress: Document, screenings: ScreeningJournal) -> Document:
    origins = Counter(item["origin"] for item in task["alphas"])
    item: Document = {
        "id": task["id"],
        "number": progress.get("number"),
        "level": task.get("level"),
        "alphas": dict(origins),
        "alpha_count": len(task["alphas"]),
        "candidate_count": None,
        "tested_before": progress.get("tested_before"),
        "tested_after": None,
        "passed": [],
        "explored": [],
        "strong": [],
        "pool": [],
        "alpha_strong": 0,
        "alpha_pooled": 0,
        "alpha_candidates": 0,
        "max_alpha_t": None,
        "parents": [parent for alpha in task["alphas"] for parent in alpha.get("parents", [])],
        "changes": [alpha.get("change") for alpha in task["alphas"] if alpha["origin"] == "variation"],
    }
    if progress.get("status") != "done" or "exploration" not in progress:
        return item
    attempt = screenings.read(progress["number"])
    exploration = progress["exploration"]
    judged = judge(attempt.result, exploration["tested_count"])
    alphas = {
        candidate["name"]
        for candidate in attempt.result["candidates"]
        if not candidate["is_base"] and candidate["pair"] is None
    }
    alpha_t = [abs(entry["t"]) for entry in judged if entry["name"] in alphas and entry["t"] is not None]
    strong = list(exploration.get("strong", ()))
    pooled = list(exploration.get("pool", ()))
    item.update(
        candidate_count=len(attempt.candidates),
        tested_after=exploration["tested_count"],
        passed=strong,
        strong=strong,
        pool=pooled,
        explored=list(exploration["explored"]),
        alpha_strong=sum(1 for name in strong if name in alphas),
        alpha_pooled=sum(1 for name in pooled if name in alphas),
        alpha_candidates=len(alphas),
        max_alpha_t=max(alpha_t, default=None),
    )
    return item


def _experiment_summary(
    task: Document, progress: Document, base: Document, journal: ExperimentJournal, screenings: ScreeningJournal
) -> Document:
    kind = progress.get("variant_kind", task.get("variant_kind"))
    item: Document = {
        "id": task["id"],
        "slot_kind": task["kind"],
        "number": progress.get("number"),
        "variant_kind": "alpha" if "alphas" in progress or "alpha" in progress else kind,
        "width": progress.get("width", task.get("width")),
        "change": progress.get("change", task.get("change")),
        "alphas": progress.get("alphas", [progress["alpha"]] if "alpha" in progress else None),
        "alpha_source": progress.get("alpha_source"),
        "adjusted_sharpe": None,
        "difference": None,
        "explored": None,
    }
    if progress.get("status") != "done" or progress.get("number") is None:
        return item
    attempt = journal.read(progress["number"])
    sharpe = attempt.adjusted_sharpe
    item["adjusted_sharpe"] = sharpe
    if sharpe is not None and base["adjusted_sharpe"] is not None:
        item["difference"] = sharpe - base["adjusted_sharpe"]
    explored = screenings.explored_keys()
    keys = experiment_keys(experiment_from_json(json.dumps(attempt.experiment)))
    item["explored"] = sorted(name for name, key in keys.items() if key in explored)
    return item


def _top(journal: ExperimentJournal, settings_id: str, quarter: str) -> Document | None:
    ranking = journal.ranking(settings_id, quarter)
    for attempt in ranking.attempts:
        if not attempt.members and not attempt.is_portfolio_trial:
            return {
                "number": attempt.number,
                "adjusted_sharpe": attempt.adjusted_sharpe,
                "beats_chance": ranking.chance_threshold is not None
                and attempt.adjusted_sharpe > ranking.chance_threshold,
            }
    return None


def _summary_text(summary: Document) -> str:
    parts = [f"{summary['week']}:"]
    for item in summary["screening"]:
        parts.append(
            f"alphas {item['alpha_count']} {item['alphas']} level {item['level']}, "
            f"passed {len(item['passed'])}, explored {len(item['explored'])}."
        )
    done = [item for item in summary["experiments"] if item["number"] is not None]
    parts.append(f"experiments {len(done)}/{len(summary['experiments'])}.")
    ranking = summary["ranking"]
    if ranking["changed"]:
        parts.append(f"rank 1 changed to attempt {ranking['end']['number']}.")
    else:
        parts.append("rank 1 unchanged.")
    return " ".join(parts)


# ── 4주 점검 ─────────────────────────────────────────────────────────────


def review(
    book: HomeworkBook,
    weeks: Sequence[str] | None = None,
    *,
    catalog_left: int | None = None,
) -> Document:
    """지난 review_weeks주의 요약으로 보고와 정체 판정, 계획을 고칠 안을 낸다. 계획은 바꾸지 않는다.

    `catalog_left`는 공개 목록에서 아직 검사하지 않은 식의 수다(모르면 None).

    @doc: knowledge/semantic/design/ExperimentsHomework.md#9-4주-점검
    """
    plan = book.plan()
    # 4주 점검은 주 회차만 센다. 예약 회차의 결과는 기록과 순위로 주 회차의 요약에 든다.
    done = [item for item in book.weeks() if not is_booked(item) and book.week(item).summary is not None]
    chosen = list(weeks) if weeks is not None else done[-plan.review_weeks :]
    if not chosen:
        raise ValueError("no summarized week to review")
    if any(is_booked(item) for item in chosen):
        raise ValueError("a review counts weeks only, not booked rounds")
    summaries = [book.week(item).summary for item in chosen]
    earlier = [book.week(item).summary for item in done if round_key(item) < round_key(chosen[0])][-len(chosen) :]
    model = _model_signals(summaries)
    alpha = _alpha_signals(summaries, earlier, catalog_left)
    report = _report(summaries)
    proposed, changes = _propose(plan, model, alpha, summaries)
    return {
        "weeks": chosen,
        "plan_revision": plan.revision,
        "report": report,
        "model": model,
        "alpha": alpha,
        "changes": changes,
        "proposed_plan": None if proposed is None else proposed.to_document(),
    }


def _verdict(count: int, prefix: str = "") -> str:
    if count >= 2:
        return f"{prefix}stalled"
    if count == 1:
        return f"{prefix}watch"
    return "progressing"


def _model_signals(summaries: Sequence[Document]) -> Document:
    starts = [summaries[0]["ranking"]["start"]["number"]]
    ends = [item["ranking"]["end"]["number"] if item["ranking"]["end"] else None for item in summaries]
    top_same = len(set(starts + ends)) == 1 and ends[0] is not None
    effects = []
    for item in summaries:
        values = [abs(entry["difference"]) for entry in item["experiments"] if entry["difference"] is not None]
        effects.append(statistics.fmean(values) if values else None)
    known = [value for value in effects if value is not None]
    shrinking = (
        len(known) >= 4
        and all(later <= earlier for earlier, later in zip(known, known[1:]))
        and statistics.fmean(known[-2:]) < statistics.fmean(known[:2]) / 2
    )
    kinds = [entry["variant_kind"] for item in summaries for entry in item["experiments"] if entry["variant_kind"]]
    places = [_place(entry["change"]) for item in summaries for entry in item["experiments"] if entry["change"] is not None]
    repeating = _share(kinds) >= 0.7 or _share(places) >= 0.6
    signals = {"top_unchanged": top_same, "effects_shrinking": shrinking, "repeating": repeating}
    return {"signals": signals, "effects": effects, "verdict": _verdict(sum(signals.values()))}


def _alpha_signals(
    summaries: Sequence[Document], earlier: Sequence[Document], catalog_left: int | None
) -> Document:
    def screened(items: Sequence[Document]) -> list[Document]:
        return [entry for item in items for entry in item["screening"] if entry["alpha_candidates"]]

    now = screened(summaries)
    # 강한 알파와 풀은 따로 센다. 정체의 판정은 둘 가운데 어느 쪽으로든 나아간 것을 본다.
    strong = sum(_count(entry, "alpha_strong") for entry in now)
    pooled = sum(_count(entry, "alpha_pooled") for entry in now)
    halves = (summaries[: len(summaries) // 2], summaries[len(summaries) // 2 :])
    rates = []
    for half in halves:
        entries = screened(half)
        candidates = sum(entry["alpha_candidates"] for entry in entries)
        advanced = sum(max(_count(entry, "alpha_strong"), _count(entry, "alpha_pooled")) for entry in entries)
        rates.append(advanced / candidates if candidates else 0.0)
    best_now = max((entry["max_alpha_t"] for entry in now if entry["max_alpha_t"] is not None), default=None)
    before = screened(earlier)
    best_before = max((entry["max_alpha_t"] for entry in before if entry["max_alpha_t"] is not None), default=None)
    origins = Counter()
    parents: list[str] = []
    changes: list[str] = []
    for item in summaries:
        for entry in item["screening"]:
            origins.update(entry["alphas"])
            parents.extend(json.dumps(parent, sort_keys=True) for parent in entry["parents"])
            changes.extend(_place(change) for change in entry["changes"] if change is not None)
    total = sum(origins.values())
    variation_share = origins.get("variation", 0) / total if total else 0.0
    top_parents = sum(count for _, count in Counter(parents).most_common(3)) / len(parents) if parents else 0.0
    signals = {
        "no_passes": bool(now) and strong == 0 and pooled == 0,
        "pass_rate_falling": rates[0] > 0 and rates[1] < rates[0] / 2,
        "power_not_rising": bool(before) and best_now is not None and best_before is not None and best_now <= best_before,
        "variation_repeating": variation_share >= 0.7 and (top_parents >= 0.6 or _share(changes) >= 0.6),
    }
    return {
        "signals": signals,
        "strong_count": strong,
        "pool_count": pooled,
        "pass_rates": rates,
        "best_t": best_now,
        "best_t_before": best_before,
        "public_list_exhausted": catalog_left is not None and catalog_left < _PUBLIC_LIST_LEFT,
        "catalog_left": catalog_left,
        "verdict": _verdict(sum(signals.values()), "alpha_"),
    }


def _count(entry: Mapping[str, Any], name: str) -> int:
    """요약의 수. 강한 알파와 풀을 나누기 전의 요약은 넘은 수(alpha_passed)를 둘 다로 읽는다."""
    return int(entry.get(name, entry.get("alpha_passed", 0)))


def _report(summaries: Sequence[Document]) -> Document:
    tops = [item["ranking"]["end"]["adjusted_sharpe"] for item in summaries if item["ranking"]["end"]]
    entries = [entry for item in summaries for entry in item["screening"]]
    candidates = sum(entry["alpha_candidates"] for entry in entries)
    by_kind: dict[str, list[float]] = {}
    for item in summaries:
        for entry in item["experiments"]:
            if entry["difference"] is not None and entry["variant_kind"]:
                by_kind.setdefault(entry["variant_kind"], []).append(entry["difference"])
    hours = [sum(item["seconds"] or 0 for item in summary["compute"]) / 3600 for summary in summaries]
    return {
        "top_change": tops[-1] - tops[0] if len(tops) >= 2 and None not in (tops[0], tops[-1]) else None,
        "rank_changes_by_homework": sum(1 for item in summaries if item["ranking"]["by_homework"]),
        "beats_chance": sum(1 for item in summaries if item["ranking"]["end"] and item["ranking"]["end"]["beats_chance"]),
        "alpha_strong_rate": sum(_count(entry, "alpha_strong") for entry in entries) / candidates if candidates else None,
        "alpha_pool_rate": sum(_count(entry, "alpha_pooled") for entry in entries) / candidates if candidates else None,
        "variants": {
            kind: {"count": len(values), "mean": statistics.fmean(values), "median": statistics.median(values)}
            for kind, values in by_kind.items()
        },
        "hours": hours,
        "unfinished_weeks": sum(1 for item in summaries if item["skipped"]),
    }


def _propose(
    plan: HomeworkPlan, model: Document, alpha: Document, summaries: Sequence[Document]
) -> tuple[HomeworkPlan | None, list[Document]]:
    """9.3의 규칙. 모델 쪽 하나와 알파 쪽 하나, 모두 둘까지 고친다."""
    changes: dict[str, Any] = {}
    notes: list[Document] = []
    verdict = model["verdict"]
    if verdict == "watch":
        kinds = dict(plan.variants["kinds"])
        used = Counter(entry["variant_kind"] for item in summaries for entry in item["experiments"] if entry["variant_kind"] in kinds)
        if used:
            most = used.most_common(1)[0][0]
            cut = kinds[most] / 2
            others = [name for name in kinds if name != most]
            kinds = {name: (kinds[name] - cut if name == most else kinds[name] + cut / len(others)) for name in kinds}
            changes["variants"] = {"kinds": kinds}
            notes.append({"side": "model", "rule": "watch", "change": f"halve {most}"})
    elif verdict == "stalled":
        if plan.variants["width"] == "small":
            kinds = dict(plan.variants["kinds"])
            if kinds["architecture"] < 0.3:
                kinds["architecture"] = 0.3
            changes["variants"] = {"width": "wide", "kinds": kinds}
            notes.append({"side": "model", "rule": "stalled", "change": "width wide, architecture 0.3"})
        else:
            notes.append(
                {"side": "model", "rule": "stalled", "change": "ask a person for a new architecture homework"}
            )
    elif sum(1 for item in summaries if item["skipped"]) >= 2:
        screening = {"alphas": max(1, plan.screening["alphas"] // 2)}
        changes["screening"] = screening
        notes.append({"side": "model", "rule": "short of time", "change": "halve screening.alphas"})
    level = plan.screening["level"]
    if alpha["verdict"] == "alpha_stalled" or (alpha["public_list_exhausted"] and level == 1):
        screening = dict(changes.get("screening", {}))
        if level < _MAX_LEVEL:
            screening["level"] = level + 1
        if alpha["public_list_exhausted"]:
            screening["sources"] = {"public_list": 0.0, "variation": 1.0}
        if screening:
            changes["screening"] = screening
        rule = "alpha_stalled" if alpha["verdict"] == "alpha_stalled" else "public list exhausted"
        notes.append(
            {
                "side": "alpha",
                "rule": rule,
                "change": f"level {screening.get('level', level)}",
                "ask_person": level + 1 >= _MAX_LEVEL or alpha["public_list_exhausted"],
            }
        )
    elif alpha["verdict"] == "alpha_watch":
        notes.append(
            {
                "side": "alpha",
                "rule": "alpha_watch",
                "change": "limit the most used parents and change kinds to 30% of the alphas",
            }
        )
    if not changes:
        return None, notes
    return plan.changed(**changes), notes


# ── 작은 도움 ────────────────────────────────────────────────────────────


def _share(values: Sequence[str]) -> float:
    if not values:
        return 0.0
    return Counter(values).most_common(1)[0][1] / len(values)


def _place(change: object) -> str:
    """바꾼 곳. 모양을 모르면 키 순서를 맞춘 JSON으로 센다."""
    if isinstance(change, Mapping) and "where" in change:
        return str(change["where"])
    return json.dumps(_plain(change), ensure_ascii=False, sort_keys=True)


def _plain(value: object) -> Any:
    return json.loads(json.dumps(value, default=_default, sort_keys=True))


def _default(value: object) -> Any:
    if isinstance(value, PartChoice):
        return {"name": value.name, "params": dict(value.params)}
    if isinstance(value, Mapping):
        return dict(value)
    if isinstance(value, tuple | set | frozenset):
        return list(value)
    return str(value)


def _alpha_document(item: Any) -> Document:
    return {
        "choice": {"name": item.choice.name, "params": dict(item.choice.params)},
        "origin": item.origin,
        "parents": [_default(parent) for parent in getattr(item, "parents", ())],
        "change": _plain(getattr(item, "change", None)),
        "level": getattr(item, "level", None),
    }


def _past_alphas(
    screenings: ScreeningJournal, proposers: Proposers, keep: Callable[[PartChoice], bool]
) -> tuple[list[Any], dict[frozenset[str], float]]:
    """성공한 검사의 알파(keep이 참인 것)와 예측력의 깎은 t값(가장 큰 것), 알파 둘의 값의 순위 상관."""
    found: dict[str, tuple[PartChoice, float]] = {}
    overlaps: dict[frozenset[str], float] = {}
    for attempt in screenings.attempts():
        if attempt.status is not AttemptStatus.SUCCEEDED or attempt.result is None:
            continue
        powers = {item["name"]: abs(item["power"]["t"]) for item in attempt.result["candidates"]}
        for choice in ScreeningRequest.from_document(attempt.request).alphas:
            t = powers.get(_column(choice), 0.0)
            key = json.dumps(choice.sort_key)
            if key not in found or found[key][1] < t:
                found[key] = (choice, t)
        for item in attempt.result["comparisons"]:
            overlaps[frozenset({item["first"], item["second"]})] = item["value_correlation"]
    return [proposers.past_alpha(choice, t) for choice, t in found.values() if keep(choice)], overlaps


def _answer_days(plan: HomeworkPlan) -> int:
    target = plan.target.normalized(PartKind.TARGET)
    return cast(Target, find_part(PartKind.TARGET, target.name)).answer_days(target.params)


def _horizon(plan: HomeworkPlan) -> int:
    target = plan.target.normalized(PartKind.TARGET)
    return cast(Target, find_part(PartKind.TARGET, target.name)).horizon_days(target.params)


def _column(choice: PartChoice) -> str:
    return cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params)


def _iso(moment: datetime) -> str:
    return require_aware(moment, "moment").astimezone(UTC).isoformat()


def _require_week(week: object) -> str:
    if not (isinstance(week, str) and _ROUND.fullmatch(week)):
        raise ValueError(f"week must look like 2027-W03 or a booked round like 2027-W03-B1, got {week!r}")
    return week


def _require_count(value: object, name: str, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer of at least {minimum}, got {value!r}")
    return value


def _require_rate(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0 <= value <= 1:
        raise ValueError(f"{name} must be a number in [0, 1], got {value!r}")
    return float(value)


def _require_mapping(value: object, name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{name} must be an object, got {value!r}")
    return value


def _require_keys(value: object, keys: set[str], name: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping) or set(value) != keys:
        found = sorted(value) if isinstance(value, Mapping) else value
        raise ValueError(f"{name} must have keys {sorted(keys)}, got {found}")
    return value


def _require_families(value: object) -> None:
    """screening.families: 계열 검사의 목록. 틀리면 ValueError."""
    if not isinstance(value, list):
        raise ValueError("screening.families must be a list")
    names: list[str] = []
    for position, item in enumerate(value):
        label = f"screening.families[{position}]"
        family = _require_keys(item, _FAMILY_KEYS, label)
        name = family["family"]
        if not (isinstance(name, str) and _FAMILY_NAME.fullmatch(name)) or name == _BASE_REFERENCE:
            raise ValueError(f"{label}.family must be a family name, got {name!r}")
        names.append(name)
        _require_count(family["alphas"], f"{label}.alphas", minimum=1)
        _require_ratios(family["sources"], _SOURCES, f"{label}.sources")
        level = _require_count(family["level"], f"{label}.level", minimum=1)
        if level > _MAX_LEVEL:
            raise ValueError(f"{label}.level must be at most {_MAX_LEVEL}, got {level}")
        if not isinstance(family["make_pairs"], bool):
            raise ValueError(f"{label}.make_pairs must be true or false")
        references = family["references"]
        if not isinstance(references, list) or not all(isinstance(entry, str) for entry in references):
            raise ValueError(f"{label}.references must be a list of names")
    if len(set(names)) != len(names):
        raise ValueError(f"screening.families must not repeat a family, got {names}")
    for position, item in enumerate(value):
        unknown = sorted(set(item["references"]) - set(names) - {_BASE_REFERENCE})
        if unknown or item["family"] in item["references"] or len(set(item["references"])) != len(item["references"]):
            raise ValueError(
                f"screening.families[{position}].references must name other families or "
                f"{_BASE_REFERENCE!r} once each, got {item['references']}"
            )


def _require_ratios(value: object, names: Sequence[str], name: str) -> None:
    ratios = _require_keys(value, set(names), name)
    for key, ratio in ratios.items():
        if isinstance(ratio, bool) or not isinstance(ratio, int | float) or ratio < 0 or not math.isfinite(ratio):
            raise ValueError(f"{name}.{key} must not be negative")
    if sum(ratios.values()) <= 0:
        raise ValueError(f"{name} must not be all zero")


def _write(path: Path, content: Mapping[str, Any]) -> None:
    text = json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False, default=_default) + "\n"
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def _read(path: Path) -> Document:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content.pop("format_version") != _FORMAT_VERSION:
            raise ValueError("unknown version")
        return content
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error


def _tried(journal: ExperimentJournal) -> set[str]:
    """이미 해 본 실험의 ID. 2020년 앞의 날을 쓴 표시가 있는 시도는 기본 자료로 해 본 것이 아니라 뺀다."""
    return {attempt.experiment_id for attempt in journal.attempts() if attempt.early_data is None}
