"""알파 검사의 요청 파일과 검사 기록, 시험한 서로 다른 후보의 수 M.

@doc: knowledge/semantic/design/Experiments.md#54-알파-검사
"""

import hashlib
import json
import os
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, date, datetime
from itertools import combinations
from pathlib import Path
from typing import cast

from roboframework.backtest import (
    BASE_FEATURES,
    ResearchSettings,
    ScreeningRun,
    alpha_columns,
)
from roboframework.features import (
    Feature,
    FittedFeature,
    PairForm,
    PartChoice,
    PartKind,
    Target,
    find_part,
)
from roboframework.features.tool_columns import is_tool_column
from roboframework.market import require_aware
from roboframework.models import (
    CandidateResult,
    Comparison,
    DailyMean,
    Experiment,
    PairLine,
    ReferenceAlpha,
    ReferenceResult,
    Screening,
    explore_candidates,
    weak_pool,
)
from roboframework.storage.files import StorageError, write_atomically

from .journal import AttemptStatus, column_hashes, quarter_at

REQUEST_FORMAT = "roboframework.screening"
_FORMAT_VERSION = 1
_KEYS = {"format", "format_version", "alphas", "target", "make_pairs"}
_PROPOSAL = "proposal.json"
_RESULT = "result.json"
_EXPLORATIONS = "explorations.json"
# 결과가 달라지게 검사를 고치면 올린다. 같은 요청을 다시 검사할지 가른다.
_REVISION = 1
_NUMBER = re.compile(r"\d{6}")


@dataclass(frozen=True, slots=True, kw_only=True)
class ScreeningCandidate:
    """검사에서 시험하는 후보 하나: 열 이름, 서로 다른 후보를 가르는 열쇠, 기본 지표인지.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """

    name: str
    key: str
    is_base: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class ScreeningRequest:
    """검사할 알파의 식과 예측 대상, 쌍을 만들지.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """

    alphas: tuple[PartChoice, ...]
    target: PartChoice
    make_pairs: bool = True

    def __post_init__(self) -> None:
        if isinstance(self.alphas, PartChoice) or not isinstance(self.alphas, Sequence):
            raise TypeError("alphas must be a sequence of PartChoice")
        alpha_columns(self.alphas)
        alphas = sorted(
            (choice.normalized(PartKind.FEATURE) for choice in self.alphas),
            key=lambda choice: choice.sort_key,
        )
        object.__setattr__(self, "alphas", tuple(alphas))
        if not isinstance(self.target, PartChoice):
            raise TypeError(f"target must be PartChoice, got {type(self.target).__name__}")
        target = self.target.normalized(PartKind.TARGET)
        if not cast(Target, find_part(PartKind.TARGET, target.name)).is_tradable:
            raise ValueError(f"{target.name} is not a return that can be traded")
        object.__setattr__(self, "target", target)
        if not isinstance(self.make_pairs, bool):
            raise TypeError(f"make_pairs must be bool, got {type(self.make_pairs).__name__}")

    @property
    def horizon_days(self) -> int:
        """예측 기간."""
        return cast(Target, find_part(PartKind.TARGET, self.target.name)).horizon_days(
            self.target.params
        )

    @property
    def id(self) -> str:
        """요청과 검사의 판으로 계산한 64자 16진수."""
        return _digest({"request": self.to_document(), "revision": _REVISION})

    def candidates(self) -> tuple[ScreeningCandidate, ...]:
        """검사가 시험하는 모든 후보. 쌍은 검사 도구가 만드는 그대로 모두 적는다."""
        choices: dict[str, tuple[PartChoice, bool]] = {}
        for choice in self.alphas:
            choices[_column(choice)] = (choice, False)
        for choice in BASE_FEATURES:
            choices.setdefault(_column(choice), (choice.normalized(PartKind.FEATURE), True))
        found = [
            ScreeningCandidate(
                name=name,
                key=feature_key(choice, self.horizon_days),
                is_base=is_base,
            )
            for name, (choice, is_base) in choices.items()
        ]
        if self.make_pairs:
            for first, second in combinations(sorted(choices), 2):
                for form in PairForm:
                    found.append(
                        ScreeningCandidate(
                            name=f"pair_{form.value}_{first}_vs_{second}",
                            key=pair_key(
                                choices[first][0], choices[second][0], form, self.horizon_days
                            ),
                            is_base=False,
                        )
                    )
        return tuple(found)

    def to_document(self) -> dict[str, object]:
        """검사 파일의 JSON 값."""
        return {
            "format": REQUEST_FORMAT,
            "format_version": _FORMAT_VERSION,
            "alphas": [_choice_document(choice) for choice in self.alphas],
            "target": _choice_document(self.target),
            "make_pairs": self.make_pairs,
        }

    @classmethod
    def from_document(cls, document: object) -> "ScreeningRequest":
        """JSON 값에서 만든다. 모르는 키나 빠진 키, 틀린 판이나 값이면 ValueError."""
        if not isinstance(document, Mapping):
            raise ValueError(f"a screening must be an object, got {type(document).__name__}")
        if set(document) != _KEYS:
            raise ValueError(f"a screening must have keys {sorted(_KEYS)}, got {sorted(document)}")
        if (document["format"], document["format_version"]) != (REQUEST_FORMAT, _FORMAT_VERSION):
            raise ValueError(
                f"unknown format {document['format']!r} version {document['format_version']!r}"
            )
        try:
            if not isinstance(document["alphas"], list):
                raise TypeError("alphas must be a list")
            return cls(
                alphas=tuple(_choice_from(item) for item in document["alphas"]),
                target=_choice_from(document["target"]),
                make_pairs=document["make_pairs"],
            )
        except (TypeError, KeyError) as error:
            raise ValueError(str(error)) from error


def read_request(path: str | os.PathLike[str]) -> ScreeningRequest:
    """검사 파일을 읽는다. 내용이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    text = Path(path).read_text(encoding="utf-8")
    try:
        document = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{path} is not JSON: {error}") from error
    return ScreeningRequest.from_document(document)


def feature_key(choice: PartChoice, horizon_days: int) -> str:
    """알파 하나의 열쇠: 맞춘 식과 예측 기간. 같으면 같은 후보다.

    에이전트의 코드가 계산한 열은 파일의 SHA-256을 뺀다. 날을 이어 파일이 바뀌어도 같은 계산은 같은 후보다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    return _canonical({"feature": _key_document(choice), "horizon_days": horizon_days})


def pair_key(first: PartChoice, second: PartChoice, form: PairForm, horizon_days: int) -> str:
    """쌍 후보의 열쇠: 부모 둘(열 이름 순서)과 모양, 예측 기간.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    parents = sorted([first, second], key=_column)
    return _canonical(
        {
            "pair": PairForm(form).value,
            "first": _key_document(parents[0]),
            "second": _key_document(parents[1]),
            "horizon_days": horizon_days,
        }
    )


def experiment_keys(experiment: Experiment) -> dict[str, str]:
    """실험의 통계량마다(열 이름) 그 후보의 열쇠. 맞추는 쌍은 부모의 식으로 센다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    horizon = experiment.horizon_days
    computed = {
        _column(choice): choice
        for choice in experiment.features
        if not isinstance(find_part(PartKind.FEATURE, choice.name), FittedFeature)
    }
    keys = {name: feature_key(choice, horizon) for name, choice in computed.items()}
    for choice in experiment.features:
        part = find_part(PartKind.FEATURE, choice.name)
        if isinstance(part, FittedFeature):
            first, second = part.parents(choice.params)
            form = PairForm(str(choice.params["form"]))
            keys[part.column(choice.params)] = pair_key(
                computed[first], computed[second], form, horizon
            )
    return keys


@dataclass(frozen=True, slots=True, kw_only=True)
class ScreeningAttempt:
    """검사 하나의 기록.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """

    number: int
    request_id: str
    request: Mapping[str, object]
    candidates: tuple[Mapping[str, object], ...]
    reason: str
    proposed_by: str
    started_at: datetime
    settings_id: str
    quarter: str
    status: AttemptStatus
    finished_at: datetime | None = None
    seconds: float | None = None
    result: Mapping[str, object] | None = None
    error: str | None = None
    references: tuple[Mapping[str, object], ...] = ()


class ScreeningJournal:
    """검사마다 번호 폴더 하나를 두는 기록. 재기 전에 적고 지우는 기능은 없다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """

    def __init__(self, directory: str | os.PathLike[str]) -> None:
        self._directory = Path(directory)

    def begin(
        self,
        request: ScreeningRequest,
        settings: ResearchSettings,
        started_at: datetime,
        *,
        reason: str,
        proposed_by: str,
        references: Sequence[Mapping[str, object]] = (),
    ) -> int:
        """재기 전에 검사와, 만든 쌍까지 모든 후보, 비교용 알파의 정의를 적고 번호를 준다."""
        if not isinstance(request, ScreeningRequest):
            raise TypeError(f"request must be ScreeningRequest, got {type(request).__name__}")
        for name, value in (("reason", reason), ("proposed_by", proposed_by)):
            if not isinstance(value, str):
                raise TypeError(f"{name} must be str, got {type(value).__name__}")
            if not value.strip():
                raise ValueError(f"{name} must not be empty")
        require_aware(started_at, "started_at")
        content = {
            "format_version": _FORMAT_VERSION,
            "request_id": request.id,
            "request": request.to_document(),
            "candidates": [asdict(item) for item in request.candidates()],
            "references": [dict(item) for item in references],
            "reason": reason,
            "proposed_by": proposed_by,
            "started_at": started_at.astimezone(UTC).isoformat(),
            "settings_id": settings.id,
            "quarter": quarter_at(started_at),
        }
        columns = column_hashes(screening_features(request.alphas, references))
        if columns:
            # 열을 읽지 않는 검사의 파일은 전과 같다.
            content["tool_columns"] = columns
        number = self._make_folder()
        _write(self._folder(number) / _PROPOSAL, content)
        return number

    def tool_columns(self, number: int) -> dict[str, str]:
        """검사가 읽은, 에이전트의 코드가 계산한 열마다(열 이름) 그 파일의 SHA-256. 없으면 빈 사전이다.

        @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
        """
        return dict(cast(Mapping, _read(self._folder(number) / _PROPOSAL).get("tool_columns", {})))

    def finish(
        self,
        number: int,
        *,
        finished_at: datetime,
        seconds: float,
        result: Mapping[str, object] | None = None,
        error: str | None = None,
    ) -> None:
        """시작한 검사에 결과나 오류를 적는다."""
        if (result is None) is (error is None):
            raise ValueError("give either a result or an error")
        folder = self._folder(number)
        if not (folder / _PROPOSAL).exists():
            raise ValueError(f"screening {number} was not started")
        if (folder / _RESULT).exists():
            raise ValueError(f"screening {number} is already finished")
        status = AttemptStatus.FAILED if result is None else AttemptStatus.SUCCEEDED
        _write(
            folder / _RESULT,
            {
                "format_version": _FORMAT_VERSION,
                "status": status.value,
                "finished_at": require_aware(finished_at, "finished_at").astimezone(UTC).isoformat(),
                "seconds": seconds,
                "result": None if result is None else dict(result),
                "error": error,
            },
        )

    def read(self, number: int) -> ScreeningAttempt:
        """번호의 검사. 없거나 읽을 수 없으면 경로를 담은 StorageError."""
        folder = self._folder(number)
        proposal = _read(folder / _PROPOSAL)
        outcome: dict[str, object] = {"status": AttemptStatus.UNFINISHED}
        try:
            if (folder / _RESULT).exists():
                result = _read(folder / _RESULT)
                outcome = {
                    "status": AttemptStatus(result["status"]),
                    "finished_at": datetime.fromisoformat(result["finished_at"]),
                    "seconds": result["seconds"],
                    "result": result["result"],
                    "error": result["error"],
                }
            return ScreeningAttempt(
                number=number,
                request_id=proposal["request_id"],
                request=proposal["request"],
                candidates=tuple(proposal["candidates"]),
                reason=proposal["reason"],
                proposed_by=proposal["proposed_by"],
                started_at=datetime.fromisoformat(proposal["started_at"]),
                settings_id=proposal["settings_id"],
                quarter=proposal["quarter"],
                references=tuple(proposal.get("references", ())),
                **outcome,
            )
        except (KeyError, TypeError, ValueError) as error:
            raise StorageError(f"cannot read {folder}: {error!r}") from error

    def attempts(self) -> tuple[ScreeningAttempt, ...]:
        """번호 순서의 모든 검사. 적다가 멈춘 빈 폴더는 내용이 없어 뺀다."""
        return tuple(
            self.read(number)
            for number in self._numbers()
            if (self._folder(number) / _PROPOSAL).exists()
        )

    def count(self) -> int:
        """적다가 멈춘 것까지 넣은 검사 횟수."""
        return len(self._numbers())

    def tested_count(self) -> int:
        """M: 지금까지 적은 모든 검사(멈추거나 실패한 것 포함)의 서로 다른 후보의 수."""
        return len({item["key"] for attempt in self.attempts() for item in attempt.candidates})

    def screened_keys(self) -> frozenset[str]:
        """성공한 검사가 잰 후보의 열쇠."""
        return frozenset(
            item["key"]
            for attempt in self.attempts()
            if attempt.status is AttemptStatus.SUCCEEDED
            for item in attempt.candidates
        )

    def explorations(self, number: int) -> tuple[dict[str, object], ...]:
        """검사에서 탐색으로 고른 기록들. 고른 순서다."""
        path = self._folder(number) / _EXPLORATIONS
        if not path.exists():
            return ()
        return tuple(_read(path)["explorations"])

    def explore(self, number: int, rate: float, chosen_at: datetime) -> dict[str, object]:
        """성공한 검사를 판정해 기록한다: 강한 알파, 약한 알파 풀에 더할 것, 탐색으로 고른 것.

        판정(강한 알파와 풀)은 그 검사를 처음 판정할 때의 M으로 한 번 정하고, 다른 확률로
        다시 부르면 그 판정을 그대로 쓰며 탐색만 새로 고른다. 같은 확률로 이미 골랐으면 그
        기록을 준다. 씨앗은 요청 ID와 번호로 정해 다시 보아도 같다. 성공하지 않은 검사면 ValueError.
        """
        if isinstance(rate, bool) or not isinstance(rate, int | float) or not 0 <= rate <= 1:
            raise ValueError(f"rate must be a number in [0, 1], got {rate!r}")
        attempt = self.read(number)
        if attempt.result is None:
            raise ValueError(f"screening {number} did not succeed")
        found = self.explorations(number)
        for record in found:
            if record["rate"] == rate:
                return record
        if found:
            tested, strong, pooled = found[0]["tested_count"], found[0]["strong"], found[0]["pool"]
            uncomputed = found[0].get("uncomputed_references", [])
        else:
            tested = self.tested_count()
            screening = rebuild_screening(attempt.result)
            # 부르는 쪽이 준 비교용 알파는 풀에 든 것이 아니다. 겹침만 재고 풀의 판정에는 쓰지 않는다.
            given = {item["name"] for item in attempt.references if item.get("given")}
            if given:
                screening = replace(
                    screening,
                    references=tuple(item for item in screening.references if item.name not in given),
                )
            strong = [item.name for item in screening.candidates if not item.is_base and item.is_strong(tested)]
            earlier = [entry for entry in self.pool() if entry["screening"] < number]
            keys = {item["name"]: item["key"] for item in attempt.candidates}
            known = {entry["key"] for entry in earlier}
            # 이미 풀에 든 알파와의 겹침을 넘기고, 같은 알파(열쇠)는 다시 넣지 않는다.
            pooled = [
                name
                for name in weak_pool(screening, tested, pool=[entry["name"] for entry in earlier])
                if keys[name] not in known
            ]
            # 계산할 수 없던 비교용 알파와의 겹침은 모르므로 겹치지 않는 것으로 보고 남긴다(E752).
            uncomputed = [item.name for item in screening.references if not item.is_computed]
        seed = exploration_seed(attempt.request_id, number)
        taken = set(pooled) | {entry["name"] for entry in self.pool() if entry["screening"] < number}
        record = {
            "rate": rate,
            "seed": seed,
            "tested_count": tested,
            "strong": list(strong),
            "pool": list(pooled),
            "uncomputed_references": list(uncomputed),
            "explored": list(explore(attempt.result, tested, rate=rate, seed=seed, pool=taken)),
            "chosen_at": require_aware(chosen_at, "chosen_at").astimezone(UTC).isoformat(),
        }
        _write(
            self._folder(number) / _EXPLORATIONS,
            {"format_version": _FORMAT_VERSION, "explorations": [*found, record]},
        )
        return record

    def pool(self) -> tuple[dict[str, object], ...]:
        """약한 알파 풀: 검사 번호 순서로 쌓인 후보. 하나는 name, key, screening, t, p_value다.

        같은 열쇠의 후보는 처음 들어온 것 하나만 둔다.
        """
        found: list[dict[str, object]] = []
        seen: set[str] = set()
        for attempt in self.attempts():
            records = self.explorations(attempt.number)
            if not records or attempt.result is None:
                continue
            keys = {item["name"]: item["key"] for item in attempt.candidates}
            values = {item["name"]: item for item in attempt.result["candidates"]}
            for name in records[0].get("pool", ()):
                key = keys[name]
                if key in seen:
                    continue
                seen.add(key)
                adjusted = values[name].get("adjusted_power") or {}
                found.append(
                    {
                        "name": name,
                        "key": key,
                        "screening": attempt.number,
                        "t": adjusted.get("t"),
                        "tested_count": records[0]["tested_count"],
                    }
                )
        return tuple(found)

    def reference_definitions(self) -> tuple[dict[str, object], ...]:
        """지금의 약한 알파 풀의 알파마다 비교용 알파의 정의. 풀의 순서이고 이름이 겹치면 앞의 것을 둔다.

        하나는 name, key, screening(넣은 검사), columns, form(쌍이 아니면 None), features(열을
        계산할 식의 목록)다. 정의는 그 알파를 넣은 검사의 검사 파일과 결과에서 찾는다.
        """
        found: list[dict[str, object]] = []
        names: set[str] = set()
        for entry in self.pool():
            name = cast(str, entry["name"])
            if name in names:
                continue
            attempt = self.read(cast(int, entry["screening"]))
            request = ScreeningRequest.from_document(attempt.request)
            choices = {_column(choice): choice for choice in request.alphas}
            for choice in BASE_FEATURES:
                choices.setdefault(_column(choice), choice.normalized(PartKind.FEATURE))
            values = {
                item["name"]: item for item in cast(Mapping, attempt.result)["candidates"]
            }
            pair = values[name].get("pair")
            if pair is None:
                columns, form = [name], None
            else:
                columns, form = [pair["first"], pair["second"]], pair["form"]
            names.add(name)
            found.append(
                {
                    "name": name,
                    "key": entry["key"],
                    "screening": entry["screening"],
                    "columns": columns,
                    "form": form,
                    "features": [_choice_document(choices[column]) for column in columns],
                }
            )
        return tuple(found)

    def explored_keys(self) -> frozenset[str]:
        """탐색으로 고른 후보의 열쇠. 모든 검사와 모든 확률의 기록을 모은다."""
        keys = set()
        for attempt in self.attempts():
            names = {
                name
                for record in self.explorations(attempt.number)
                for name in record["explored"]
            }
            keys |= {item["key"] for item in attempt.candidates if item["name"] in names}
        return frozenset(keys)

    def find_result(self, request_id: str, settings_id: str, quarter: str) -> ScreeningAttempt | None:
        """같은 요청을 같은 연구 설정과 분기(같은 검사 기간)에서 이미 성공한 검사."""
        for attempt in self.attempts():
            if attempt.status is AttemptStatus.SUCCEEDED and (
                attempt.request_id,
                attempt.settings_id,
                attempt.quarter,
            ) == (request_id, settings_id, quarter):
                return attempt
        return None

    def _numbers(self) -> list[int]:
        if not self._directory.exists():
            return []
        return sorted(
            int(path.name)
            for path in self._directory.iterdir()
            if path.is_dir() and _NUMBER.fullmatch(path.name)
        )

    def _folder(self, number: int) -> Path:
        return self._directory / f"{number:06d}"

    def _make_folder(self) -> int:
        self._directory.mkdir(parents=True, exist_ok=True)
        number = max(self._numbers(), default=0) + 1
        while True:
            try:
                self._folder(number).mkdir()
                return number
            except FileExistsError:
                number += 1


def summarize_screening(run: ScreeningRun) -> dict[str, object]:
    """검사 결과를 JSON에 적을 값으로 줄인다. 기준(M에 달린 t값)은 적지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    period = run.period
    screening = run.screening
    return {
        "period": {
            "first_day": period.first_day.isoformat(),
            "last_day": period.last_day.isoformat(),
            "data_end": period.data_end.isoformat(),
            "comparison_start": period.comparison_start.isoformat(),
            "split": _days(asdict(period.split)),
        },
        "first_day": screening.first_day.isoformat(),
        "last_day": screening.last_day.isoformat(),
        "day_count": screening.day_count,
        "answer_days": screening.answer_days,
        "candidates": [
            {
                "name": item.name,
                "is_base": item.is_base,
                "pair": None
                if item.pair is None
                else {
                    "first": item.pair.first,
                    "second": item.pair.second,
                    "form": item.pair.form.value,
                    "first_slope": asdict(item.pair.first_slope),
                    "second_slope": asdict(item.pair.second_slope),
                    "is_unstable": item.pair.is_unstable,
                },
                "power": asdict(item.power),
                "null_scale": item.null_scale,
                "persistence": item.persistence,
                "adjusted_power": None
                if item.adjusted_power is None
                else asdict(item.adjusted_power),
                "adjusted_halves": None
                if item.adjusted_halves is None
                else list(item.adjusted_halves),
                "in_parents": item.in_parents,
            }
            for item in screening.candidates
        ],
        "comparisons": [
            {
                "first": item.first,
                "second": item.second,
                "value_correlation": item.value_correlation,
                "power_correlation": item.power_correlation,
                "twisted": None
                if item.twisted is None
                else {
                    "actual": item.twisted.actual,
                    "fake": item.twisted.fake,
                    "difference": asdict(item.twisted.difference),
                },
                "overlaps": item.overlaps,
                "is_same": item.is_same,
            }
            for item in screening.comparisons
        ],
        "references": [
            {
                "name": item.name,
                "columns": list(item.columns),
                "form": None if item.form is None else item.form.value,
                "day_count": item.day_count,
                "correlations": None if item.correlations is None else dict(item.correlations),
                "is_computed": item.is_computed,
                "errors": {
                    column: run.reference_errors[column]
                    for column in item.columns
                    if column in run.reference_errors
                },
            }
            for item in screening.references
        ],
    }


def exploration_seed(request_id: str, number: int) -> int:
    """탐색의 씨앗. 요청 ID와 검사 번호로 정해 다시 보아도 같다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    digest = hashlib.sha256(f"{request_id}:{number}".encode()).hexdigest()
    return int(digest[:16], 16)


def rebuild_screening(result: Mapping[str, object]) -> Screening:
    """기록한 검사 결과(result.json의 result)에서 판정에 쓰는 값으로 검사 결과를 다시 세운다.

    예측력, 기본 지표를 뺀 예측력과 그 앞뒤 두 쪽, 배율, 쌍의 모양, 값의 순위 상관, 비교용 알파와의
    상관을 세운다.
    두 쪽을 적기 전의 결과는 그 값이 없어 약한 알파 풀에 들지 못한다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    candidates = []
    for item in result["candidates"]:
        pair = item["pair"]
        adjusted = item.get("adjusted_power")
        halves = item.get("adjusted_halves")
        candidates.append(
            CandidateResult(
                name=item["name"],
                is_base=item["is_base"],
                pair=None
                if pair is None
                else PairLine(
                    first=pair["first"],
                    second=pair["second"],
                    form=PairForm(pair["form"]),
                    first_slope=DailyMean(**pair["first_slope"]),
                    second_slope=DailyMean(**pair["second_slope"]),
                ),
                power=DailyMean(**item["power"]),
                null_scale=item["null_scale"],
                persistence=item["persistence"],
                adjusted_power=None if adjusted is None else DailyMean(**adjusted),
                adjusted_halves=None if halves is None else (float(halves[0]), float(halves[1])),
            )
        )
    comparisons = tuple(
        Comparison(
            first=item["first"],
            second=item["second"],
            value_correlation=item["value_correlation"],
            power_correlation=item["power_correlation"],
            twisted=None,
        )
        for item in result["comparisons"]
    )
    return Screening(
        first_day=date.fromisoformat(result["first_day"]),
        last_day=date.fromisoformat(result["last_day"]),
        day_count=result["day_count"],
        answer_days=result["answer_days"],
        candidates=tuple(candidates),
        comparisons=comparisons,
        references=tuple(
            ReferenceResult(
                name=item["name"],
                columns=tuple(item["columns"]),
                form=None if item["form"] is None else PairForm(item["form"]),
                day_count=item["day_count"],
                correlations=None if item["correlations"] is None else dict(item["correlations"]),
            )
            # 비교용 알파를 적기 전의 결과에는 이 키가 없다.
            for item in result.get("references", ())
        ),
    )


def reference_inputs(
    definitions: Sequence[Mapping[str, object]],
) -> tuple[tuple[ReferenceAlpha, ...], tuple[PartChoice, ...]]:
    """비교용 알파의 정의(검사 기록의 references)에서 검사에 넘길 비교용 알파와 계산할 식.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    references = tuple(
        ReferenceAlpha(
            name=item["name"],
            columns=tuple(item["columns"]),
            form=None if item["form"] is None else PairForm(item["form"]),
        )
        for item in definitions
    )
    choices = {
        _canonical(feature): _choice_from(feature)
        for item in definitions
        for feature in item["features"]
    }
    return references, tuple(choices.values())


def given_references(
    choices: Sequence[PartChoice], horizon_days: int
) -> tuple[dict[str, object], ...]:
    """부르는 쪽이 준 알파(다른 검사 요청의 알파, 기본 통계량)를 비교용 알파의 정의로 바꾼다.

    하나는 풀의 정의와 같은 모양이고 `screening`이 None, `given`이 참이다. 열 이름이 겹치면 앞의
    것을 둔다. 종목마다의 숫자가 아닌 통계량이면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    found: dict[str, dict[str, object]] = {}
    for choice in choices:
        if not isinstance(choice, PartChoice):
            raise TypeError(f"references must hold PartChoice, got {type(choice).__name__}")
        normalized = choice.normalized(PartKind.FEATURE)
        (name,) = alpha_columns([normalized])
        found.setdefault(
            name,
            {
                "name": name,
                "key": feature_key(normalized, horizon_days),
                "screening": None,
                "columns": [name],
                "form": None,
                "features": [_choice_document(normalized)],
                "given": True,
            },
        )
    return tuple(found.values())


def screening_features(
    alphas: Sequence[PartChoice], references: Sequence[Mapping[str, object]]
) -> tuple[PartChoice, ...]:
    """검사가 계산하는 통계량: 알파와, 비교용 알파의 정의에 든 식.

    @doc: knowledge/semantic/design/Experiments.md#59-에이전트의-코드가-계산한-열
    """
    return (*alphas, *reference_inputs(references)[1])


def merge_references(
    pool: Sequence[Mapping[str, object]],
    given: Sequence[Mapping[str, object]],
    request: ScreeningRequest,
) -> tuple[dict[str, object], ...]:
    """풀의 비교용 알파에 준 것을 더한다. 풀과 이름이 같거나 이 요청의 후보인 것은 더하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    taken = {cast(str, item["name"]) for item in pool}
    taken |= {item.name for item in request.candidates()}
    merged = [dict(item) for item in pool]
    for item in given:
        if item["name"] not in taken:
            taken.add(cast(str, item["name"]))
            merged.append(dict(item))
    return tuple(merged)


def explore(
    result: Mapping[str, object],
    tested: int,
    *,
    rate: float,
    seed: int,
    pool: Collection[str] | None = None,
) -> tuple[str, ...]:
    """기록한 검사 결과로 explore_candidates를 부른다. 강한 알파도 풀도 아닌 것에서 고른다.

    `pool`은 풀에 든 후보의 이름이다(주지 않으면 이 검사만으로 정한 풀).

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    return explore_candidates(
        rebuild_screening(result), max(tested, 1), rate=rate, seed=seed, pool=pool
    )


def judge(result: Mapping[str, object], tested: int) -> list[dict[str, object]]:
    """지금의 M으로 후보마다 판정의 t값(기본 지표가 아니면 기본 지표를 뺀 예측력), p값,
    넘어야 하는 t값과 강한 알파인지를 다시 계산한다. `passes`는 `strong`과 같다(예전 이름).

    @doc: knowledge/semantic/design/Experiments.md#54-알파-검사
    """
    screening = rebuild_screening(result)
    tested = max(tested, 1)
    return [
        {
            "name": item.name,
            "t": item.judged_t,
            "power_t": item.power.t,
            "p_value": item.p_value,
            "required_t": item.required_t(tested),
            "strong": item.is_strong(tested),
            "passes": item.is_strong(tested),
        }
        for item in screening.candidates
    ]


def _column(choice: PartChoice) -> str:
    return cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params)


def _choice_document(choice: PartChoice) -> dict[str, object]:
    return {"name": choice.name, "params": dict(choice.params)}


def _key_document(choice: PartChoice) -> dict[str, object]:
    document = _choice_document(choice)
    if is_tool_column(choice):
        del document["params"]["sha256"]  # type: ignore[attr-defined]
    return document


def _choice_from(value: object) -> PartChoice:
    if not isinstance(value, Mapping) or set(value) != {"name", "params"}:
        raise ValueError(f"a part must be an object with name and params, got {value!r}")
    if not isinstance(value["params"], Mapping):
        raise ValueError(f"params must be an object, got {value['params']!r}")
    return PartChoice(value["name"], dict(value["params"]))


def _canonical(content: object) -> str:
    return json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _digest(content: object) -> str:
    return hashlib.sha256(_canonical(content).encode("utf-8")).hexdigest()


def _days(values: dict[str, object]) -> dict[str, object]:
    return {
        name: value.isoformat() if isinstance(value, date) else value
        for name, value in values.items()
    }


def _write(path: Path, content: Mapping[str, object]) -> None:
    text = json.dumps(content, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def _read(path: Path) -> dict[str, object]:
    try:
        content = json.loads(path.read_text(encoding="utf-8"))
        if content["format_version"] != _FORMAT_VERSION:
            raise ValueError(f"unknown version {content['format_version']}")
        return content
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise StorageError(f"cannot read {path}: {error!r}") from error
