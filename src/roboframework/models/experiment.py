"""실험 하나의 값, JSON, 실험 ID.

@doc: knowledge/semantic/design/Models.md#112-실험-파일
"""

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import cast

from roboframework.features import (
    Column,
    ColumnScope,
    DataKind,
    Feature,
    FittedFeature,
    ParameterSpec,
    Part,
    PartChoice,
    PartKind,
    SequenceFeature,
    TablePart,
    Target,
    UniverseRule,
    find_part,
    required_tool_columns,
    risk_premium_name,
)

from ._checks import require_name
from .architecture import Architecture
from .calibration import CALIBRATION_REVISION, EVIDENCE, MIN_HORIZONS

FORMAT = "roboframework.experiment"
FORMAT_VERSION = 1

_COUNT = ParameterSpec(type=int, minimum=1, maximum=100_000)
_SEED = ParameterSpec(type=int, minimum=0, maximum=2**32 - 1)
_KEYS = {
    "format",
    "format_version",
    "periods",
    "universe",
    "features",
    "target",
    "architecture",
    "seed",
}
_CALIBRATION = "calibration"
_SCOPES = (ColumnScope.STOCK, ColumnScope.SEQUENCE, ColumnScope.UNIVERSE)


class ExperimentError(ValueError):
    """실험 파일의 내용이 틀림.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class Experiment:
    """학습과 검증의 길이, 부품, 씨앗. 만들 때 뜻이 같은 값을 하나로 맞춘다.

    @doc: knowledge/semantic/design/Models.md#112-실험-파일
    @doc: knowledge/semantic/design/Features.md#118-dailyseries의-새-열
    """

    training_days: int
    validation_days: int
    universe: PartChoice
    features: tuple[PartChoice, ...]
    target: PartChoice
    architecture: PartChoice
    seed: int = 0
    # 예측의 크기를 맞추는 방법. None이면 맞추지 않으며, 이 뜻은 앞으로도 바뀌지 않는다.
    calibration: str | None = None

    def __post_init__(self) -> None:
        for name in ("training_days", "validation_days"):
            object.__setattr__(self, name, _COUNT.normalize(getattr(self, name), name))
        object.__setattr__(self, "seed", _SEED.normalize(self.seed, "seed"))
        for name in ("universe", "target", "architecture"):
            choice = _require_choice(getattr(self, name), name)
            object.__setattr__(self, name, choice.normalized(PartKind(name)))
        if isinstance(self.features, str) or not self.features:
            raise ValueError("features must have at least one feature")
        features = sorted(
            (_require_choice(item, "feature").normalized(PartKind.FEATURE) for item in self.features),
            key=lambda choice: choice.sort_key,
        )
        object.__setattr__(self, "features", tuple(features))
        names = [require_name(column.name, "column name") for column in self.columns]
        if len(set(names)) != len(names):
            raise ValueError(f"features must not repeat, got columns {names}")
        self._check_fitted_features()
        self._require_features(self._target, self.target)
        self._require_features(self._architecture, self.architecture)
        self._architecture.check_columns(self.columns, self.architecture.params)
        for name in ("training_days", "validation_days"):
            if getattr(self, name) <= self.answer_days:
                raise ValueError(
                    f"{name} must be more than the {self.answer_days} days until the answer, "
                    f"got {getattr(self, name)}"
                )

        if self.calibration is not None:
            self._check_calibration()

    def _check_calibration(self) -> None:
        if self.calibration != EVIDENCE:
            raise ValueError(f"calibration must be {EVIDENCE!r}, got {self.calibration!r}")
        if not self.is_tradable:
            raise ValueError("calibration needs a target that can be traded")
        if (
            any(column.scope is ColumnScope.UNIVERSE for column in self.columns)
            and not self._architecture.market_features_for_stocks
        ):
            # 시장의 몫을 보정과 구조가 함께 정하게 된다(I62).
            raise ValueError(
                "calibration cannot be used with features of the whole universe in "
                f"{self.architecture.name}, which uses them for the market share"
            )
        # 정답이 아직 없는 마지막 날들은 배우지 못한다.
        needed = (MIN_HORIZONS + 1) * self.answer_days
        if self.training_days < needed:
            raise ValueError(
                f"calibration needs training_days of at least {needed}, got {self.training_days}"
            )

    def _check_fitted_features(self) -> None:
        observed = {
            column.name for column in self.observed_columns if column.scope is ColumnScope.STOCK
        }
        for choice in self.fitted_features:
            feature = cast(FittedFeature, find_part(PartKind.FEATURE, choice.name))
            for parent in feature.parents(choice.params):
                if parent not in observed:
                    raise ValueError(
                        f"{feature.column(choice.params)} needs the column {parent} of another "
                        f"feature in this experiment that is computed from prices, "
                        f"got {sorted(observed)}"
                    )

    def _require_features(self, part: TablePart, choice: PartChoice) -> None:
        for needed in part.required_features(choice.params):
            needed = needed.normalized(PartKind.FEATURE)
            if needed not in self.features:
                raise ValueError(
                    f"{part.name} needs the feature {needed.name} with {dict(needed.params)}"
                )

    @property
    def id(self) -> str:
        """씨앗을 뺀 값과 부품의 판으로 계산한 64자 16진수."""
        document = _to_document(self)
        del document["seed"]
        text = _canonical({"experiment": document, "parts": self.part_revisions})
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    @property
    def part_revisions(self) -> list[dict[str, str | int]]:
        """쓴 부품마다의 종류, 이름, 판. 종류와 이름 순이고 겹치지 않는다."""
        parts = {(part.kind.value, part.name): part.revision for part in self._parts}
        if self.calibration is not None:
            parts[_CALIBRATION, self.calibration] = CALIBRATION_REVISION
        return [
            {"kind": kind, "name": name, "revision": revision}
            for (kind, name), revision in sorted(parts.items())
        ]

    @property
    def columns(self) -> tuple[Column, ...]:
        """모델 구조가 받는 열. 종목마다의 숫자, 흐름, 종목군 전체의 순서이고 그 안은 features의 순서다."""
        columns = []
        for choice in self.features:
            feature = cast(Feature, find_part(PartKind.FEATURE, choice.name))
            name = feature.column(choice.params)
            if isinstance(feature, SequenceFeature):
                length = feature.length(choice.params)
                needs_scaling = feature.needs_scaling(choice.params)
                columns.append(Column(name, feature.scope, length, needs_scaling))
            else:
                columns.append(Column(name, feature.scope))
        return tuple(sorted(columns, key=lambda column: _SCOPES.index(column.scope)))

    @property
    def fitted_features(self) -> tuple[PartChoice, ...]:
        """학습 자료로 맞추는 통계량. 모델 안에서 계산하고 시세에서 계산하지 않는다."""
        return tuple(choice for choice in self.features if _is_fitted(choice))

    @property
    def computed_features(self) -> tuple[PartChoice, ...]:
        """시세에서 계산하는 통계량. Observation에 드는 것이다."""
        return tuple(choice for choice in self.features if not _is_fitted(choice))

    @property
    def observed_columns(self) -> tuple[Column, ...]:
        """columns에서 학습 자료로 맞추는 통계량의 열을 뺀 것. 순서는 같다."""
        fitted = {
            cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params)
            for choice in self.fitted_features
        }
        return tuple(column for column in self.columns if column.name not in fitted)

    @property
    def window(self) -> int:
        """통계량과 종목군에 필요한 거래일 수. 그날을 포함한다."""
        rule = cast(UniverseRule, find_part(PartKind.UNIVERSE, self.universe.name))
        windows = [rule.window(self.universe.params)]
        for choice in self.features:
            feature = cast(Feature, find_part(PartKind.FEATURE, choice.name))
            windows.append(feature.window(choice.params))
        return max(windows)

    @property
    def uses_full_bars(self) -> bool:
        """시가·고가·저가가 필요한 통계량이나 예측 대상을 골랐으면 참."""
        return self._target.buys_at_next_open or any(
            cast(Feature, find_part(PartKind.FEATURE, choice.name)).uses_full_bars(choice.params)
            for choice in self.features
        )

    @property
    def indexes(self) -> tuple[str, ...]:
        """통계량이 종가를 쓰는 지수의 이름. 이름순이고 겹치지 않는다."""
        return tuple(
            sorted(
                {
                    name
                    for choice in self.features
                    for name in cast(Feature, find_part(PartKind.FEATURE, choice.name)).indexes(
                        choice.params
                    )
                }
            )
        )

    @property
    def horizon_days(self) -> int:
        """들고 있는 기간(거래일). 다시 고르는 주기와 무위험 수익률에 쓴다."""
        return self._target.horizon_days(self.target.params)

    @property
    def answer_days(self) -> int:
        """정답을 알기까지 그날 뒤로 필요한 거래일 수. 학습과 검증의 간격에 쓴다."""
        return self._target.answer_days(self.target.params)

    @property
    def is_tradable(self) -> bool:
        """매매할 수 있는 예측 대상이면 참."""
        return self._target.is_tradable

    @property
    def prediction_name(self) -> str:
        """모델이 내는 예측의 이름."""
        if self.is_tradable:
            return risk_premium_name(self.horizon_days)
        return self._target.prediction_name(self.target.params)

    @property
    def data(self) -> frozenset[DataKind]:
        """부품이 쓰는 자료의 종류. 매매할 수 있으면 금리도 쓴다. 식은 읽는 입력에 따라 더한다."""
        kinds = frozenset[DataKind]().union(*(part.data for part in self._parts))
        for choice in self.features:
            kinds |= cast(Feature, find_part(PartKind.FEATURE, choice.name)).data_for(choice.params)
        return kinds | {DataKind.RISK_FREE_RATE} if self.is_tradable else kinds

    @property
    def external_inputs(self) -> tuple[str, ...]:
        """통계량이 읽는 시세 밖의 입력(Features.md 11.1). 이름순이고 겹치지 않는다."""
        names: set[str] = set()
        for choice in self.features:
            names.update(cast(Feature, find_part(PartKind.FEATURE, choice.name)).external_inputs(choice.params))
        return tuple(sorted(names))

    @property
    def uses_external_data(self) -> bool:
        """시세 밖의 입력을 읽는 통계량을 골랐으면 참. 그때만 backtest가 그 열을 읽는다."""
        return bool(self.external_inputs)

    @property
    def tool_columns(self) -> tuple[str, ...]:
        """통계량이 읽는, 격리에서 계산한 열 파일의 SHA-256. 이름순이고 없으면 빈 튜플이다.

        @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
        """
        return required_tool_columns(self.features)

    @property
    def uses_tool_columns(self) -> bool:
        """격리에서 계산한 열을 읽는 통계량을 골랐으면 참. 매일의 목표와 확인은 이런 실험을 거절한다.

        @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
        """
        return bool(self.tool_columns)

    @property
    def _parts(self) -> list[Part]:
        return [
            find_part(PartKind.UNIVERSE, self.universe.name),
            *(find_part(PartKind.FEATURE, choice.name) for choice in self.features),
            self._target,
            self._architecture,
        ]

    @property
    def _target(self) -> Target:
        return cast(Target, find_part(PartKind.TARGET, self.target.name))

    @property
    def _architecture(self) -> Architecture:
        return cast(Architecture, find_part(PartKind.ARCHITECTURE, self.architecture.name))


def _is_fitted(choice: PartChoice) -> bool:
    return isinstance(find_part(PartKind.FEATURE, choice.name), FittedFeature)


def experiment_to_json(experiment: Experiment) -> str:
    """실험을 하나로 맞춘 모양의 JSON으로 바꾼다.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    if not isinstance(experiment, Experiment):
        raise TypeError(f"experiment must be Experiment, got {type(experiment).__name__}")
    document = _to_document(experiment)
    return json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def experiment_from_json(text: str) -> Experiment:
    """JSON에서 실험을 만든다. 틀리면 ExperimentError.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    if not isinstance(text, str):
        raise TypeError(f"text must be str, got {type(text).__name__}")
    try:
        return _from_document(json.loads(text, object_pairs_hook=_without_repeats))
    except (TypeError, ValueError, OverflowError, RecursionError) as error:
        raise ExperimentError(f"invalid experiment: {error}") from error


def write_experiment(experiment: Experiment, path: str | os.PathLike[str]) -> None:
    """UTF-8 JSON 파일로 쓴다. 있는 파일은 덮지 않는다.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    text = experiment_to_json(experiment)
    with Path(path).open("x", encoding="utf-8") as handle:
        handle.write(text)


def read_experiment(path: str | os.PathLike[str]) -> Experiment:
    """UTF-8 JSON 파일에서 읽는다. 틀리면 ExperimentError.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """
    try:
        text = Path(path).read_bytes().decode("utf-8")
    except UnicodeDecodeError as error:
        raise ExperimentError(f"experiment file is not UTF-8: {error}") from error
    return experiment_from_json(text)


def _to_document(experiment: Experiment) -> dict[str, object]:
    document: dict[str, object] = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "periods": {
            "training_days": experiment.training_days,
            "validation_days": experiment.validation_days,
        },
        "universe": _choice_to_document(experiment.universe),
        "features": [_choice_to_document(choice) for choice in experiment.features],
        "target": _choice_to_document(experiment.target),
        "architecture": _choice_to_document(experiment.architecture),
        "seed": experiment.seed,
    }
    # 끈 실험에는 적지 않아, 이 항목이 생기기 전의 실험과 ID가 같다.
    if experiment.calibration is not None:
        document[_CALIBRATION] = {"name": experiment.calibration}
    return document


def _from_document(document: object) -> Experiment:
    is_calibrated = isinstance(document, dict) and _CALIBRATION in document
    keys = _KEYS | {_CALIBRATION} if is_calibrated else _KEYS
    fields = _require_object(document, keys, "experiment")
    if fields["format"] != FORMAT:
        raise ValueError(f"format must be {FORMAT!r}, got {fields['format']!r}")
    # 1.0이나 true가 정수 1과 같다고 비교되므로 타입도 본다.
    version = fields["format_version"]
    if type(version) is not int or version != FORMAT_VERSION:
        raise ValueError(f"format_version must be {FORMAT_VERSION}, got {version!r}")
    periods = _require_object(
        fields["periods"], {"training_days", "validation_days"}, "periods"
    )
    if not isinstance(fields["features"], list):
        raise ValueError("features must be a JSON array")
    return Experiment(
        training_days=periods["training_days"],
        validation_days=periods["validation_days"],
        universe=_choice_from_document(fields["universe"], "universe"),
        features=tuple(_choice_from_document(item, "feature") for item in fields["features"]),
        target=_choice_from_document(fields["target"], "target"),
        architecture=_choice_from_document(fields["architecture"], "architecture"),
        seed=fields["seed"],
        calibration=_require_object(fields[_CALIBRATION], {"name"}, _CALIBRATION)["name"]
        if is_calibrated
        else None,
    )


def _choice_to_document(choice: PartChoice) -> dict[str, object]:
    return {"name": choice.name, "params": dict(choice.params)}


def _choice_from_document(value: object, name: str) -> PartChoice:
    fields = _require_object(value, {"name", "params"}, name)
    return PartChoice(fields["name"], fields["params"])


def _require_choice(value: object, name: str) -> PartChoice:
    if not isinstance(value, PartChoice):
        raise TypeError(f"{name} must be PartChoice, got {type(value).__name__}")
    return value


def _require_object(value: object, keys: set[str], name: str) -> dict:
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a JSON object, got {type(value).__name__}")
    if set(value) != keys:
        raise ValueError(f"{name} must have keys {sorted(keys)}, got {sorted(value)}")
    return value


def _without_repeats(pairs: list[tuple[str, object]]) -> dict[str, object]:
    # 같은 키가 두 번 있으면 json은 뒤의 것만 남겨, 적은 것과 다른 실험이 조용히 돈다.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError(f"repeated keys in {[key for key, _ in pairs]}")
    return result


def _canonical(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
