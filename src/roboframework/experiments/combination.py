"""이미 성공한 시도들의 예측을 합치기 전에 고르고 검사한다.

@doc: knowledge/semantic/design/Experiments.md#52-예측-합치기
"""

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import TYPE_CHECKING

from roboframework.backtest import PredictionTable, ResearchSettings
from roboframework.models import experiment_from_json

from .prediction_file import DailyValues

if TYPE_CHECKING:
    from .journal import Attempt, ExperimentJournal

_FORMAT = "roboframework.combination"
_FORMAT_VERSION = 1
_METHOD = "mean_rank"
# 결과가 달라지게 합치는 계산을 고치면 올린다.
_REVISION = 2


@dataclass(frozen=True, slots=True, kw_only=True)
class Combination:
    """예측을 합친 시도들의 번호와 실험 ID.

    @doc: knowledge/semantic/design/Experiments.md#52-예측-합치기
    """

    members: Mapping[int, str]

    def __post_init__(self) -> None:
        members = dict(sorted(self.members.items()))
        if len(members) < 2:
            raise ValueError(f"need at least two attempts to combine, got {list(members)}")
        if len(set(members.values())) != len(members):
            raise ValueError(f"attempts {list(members)} must be different experiments")
        object.__setattr__(self, "members", MappingProxyType(members))

    @property
    def id(self) -> str:
        """합치는 방법과 멤버의 실험 ID로 계산한 64자 16진수. 번호와 순서는 보지 않는다."""
        content = {
            "method": _METHOD,
            "revision": _REVISION,
            "members": sorted(self.members.values()),
        }
        return hashlib.sha256(json.dumps(content, sort_keys=True).encode("utf-8")).hexdigest()

    def to_document(self) -> dict[str, object]:
        """시도 기록에 실험 대신 적을 값."""
        return {
            "format": _FORMAT,
            "format_version": _FORMAT_VERSION,
            "method": _METHOD,
            "members": [
                {"number": number, "experiment_id": experiment_id}
                for number, experiment_id in self.members.items()
            ],
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class Members:
    """합칠 수 있다고 검사한 시도들과 그 예측. 번호 순서다.

    @doc: knowledge/semantic/design/Experiments.md#52-예측-합치기
    """

    attempts: "tuple[Attempt, ...]"
    tables: tuple[PredictionTable, ...]
    returns: tuple[DailyValues, ...]
    horizon_days: int
    start: date

    @property
    def combination(self) -> Combination:
        """시도로 적을 이름."""
        return Combination(
            members={attempt.number: attempt.experiment_id for attempt in self.attempts}
        )


def load_members(
    journal: "ExperimentJournal",
    numbers: Sequence[int],
    settings: ResearchSettings,
    quarter: str,
) -> Members:
    """시도들을 읽고 함께 합칠 수 있는지 검사한다. 어긋나면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#52-예측-합치기
    """
    # journal이 이 모듈을 가져오므로 여기서 가져온다.
    from .journal import refuse_early_data

    if len(set(numbers)) != len(numbers):
        raise ValueError(f"attempts must not repeat, got {list(numbers)}")
    missing = set(numbers) - {attempt.number for attempt in journal.attempts()}
    if missing:
        raise ValueError(f"no attempts with the numbers {sorted(missing)}")
    attempts = tuple(journal.read(number) for number in sorted(numbers))
    for attempt in attempts:
        refuse_early_data(attempt, "in a combination")
    # 같은 실험이 겹치거나 하나뿐이면 예측을 읽기 전에 거부한다.
    Combination(members={attempt.number: attempt.experiment_id for attempt in attempts})
    experiments = []
    for attempt in attempts:
        if attempt.result is None:
            raise ValueError(f"attempt {attempt.number} did not succeed")
        if (attempt.settings_id, attempt.quarter) != (settings.id, quarter):
            raise ValueError(
                f"attempt {attempt.number} was run with other research settings or in "
                f"another quarter than {quarter}"
            )
        if attempt.members:
            raise ValueError(f"attempt {attempt.number} is already a combination")
        if attempt.is_portfolio_trial:
            raise ValueError(f"attempt {attempt.number} is a portfolio trial, not an experiment")
        experiment = experiment_from_json(json.dumps(attempt.experiment))
        if not experiment.is_tradable:
            raise ValueError(f"attempt {attempt.number} predicts something that cannot be traded")
        settings.require_calibration_choice(experiment)
        experiments.append(experiment)
    targets = [experiment.target for experiment in experiments]
    if any(target != targets[0] for target in targets):
        raise ValueError(f"attempts must have the same target, got {targets}")
    saved = [journal.read_predictions(attempt.number) for attempt in attempts]
    return Members(
        attempts=attempts,
        tables=tuple(item.table for item in saved),
        returns=tuple(item.returns for item in saved),
        horizon_days=experiments[0].horizon_days,
        start=max(
            date.fromisoformat(attempt.result["folds"][0]["validation_start"])
            for attempt in attempts
        ),
    )
