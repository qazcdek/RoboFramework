"""종목군 안의 순위를 쓰는 선형 구조 둘.

@doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
"""

import json
import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict
from types import MappingProxyType

from roboframework.features import (
    Column,
    ColumnScope,
    FeatureDay,
    Parameters,
    ParameterSpec,
    TrainingExamples,
    register_part,
)

from ._checks import require_real
from ._least_squares import fit_rank_coefficients
from ._ranks import rank_scores
from .architecture import Architecture, FittedModel
from .universe_return import UniverseReturnFit, fit_universe_return

_FILE = "coefficients.json"


class RankLinearFit(FittedModel):
    """통계량의 순위에 계수를 곱해 더하고, 있으면 종목군 평균의 예측을 더한다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    def __init__(
        self, coefficients: Mapping[str, float], universe_return: UniverseReturnFit | None = None
    ) -> None:
        self.coefficients = MappingProxyType(dict(coefficients))
        self.universe_return = universe_return

    def predict(self, day: FeatureDay) -> Sequence[float]:
        """줄마다의 예측."""
        names = tuple(
            column.name for column in day.columns if column.scope is ColumnScope.STOCK
        )
        if names != tuple(self.coefficients):
            raise ValueError(f"model needs columns {list(self.coefficients)}, got {list(names)}")
        weights = tuple(self.coefficients.values())
        scores = _scores(day)
        common = 0.0
        if self.universe_return is not None:
            # 시장 흐름을 쓰지 않으면 열이 없고 기울기가 0이라 어떤 값이든 과거 평균이 된다.
            feature = day.universe_values[0] if day.universe_values else 0.0
            common = self.universe_return.predict(feature)
        return [
            common + math.sumprod(weights, row) for row in zip(*scores, strict=True)
        ]

    def to_files(self) -> Mapping[str, bytes]:
        """계수를 담은 JSON 파일 하나."""
        document = {
            "coefficients": dict(self.coefficients),
            "universe_return": None
            if self.universe_return is None
            else asdict(self.universe_return),
        }
        text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        return {_FILE: text.encode("utf-8")}


class RankLinear(Architecture):
    """종목마다의 통계량만 쓰는 순위 선형 회귀.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    name = "rank_linear"

    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        """종목마다의 통계량이 하나 이상이고 종목군 전체의 통계량은 없어야 한다."""
        _require_columns(self.name, columns, universe_count=0)

    def fit(self, examples: TrainingExamples, params: Parameters, seed: int) -> FittedModel:
        """정답을 순위 점수로 설명하는 최소제곱 계수를 구한다."""
        return RankLinearFit(
            _fit_coefficients(examples, (day.targets for day in examples.days))
        )

    def load(self, files: Mapping[str, bytes]) -> FittedModel:
        """계수 파일에서 다시 만든다."""
        return _load(files, with_average=False)


class RankLinearWithAverage(Architecture):
    """종목의 몫은 순위로, 종목군 평균은 과거 평균이나 시장 흐름으로 배운다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    name = "rank_linear_with_average"
    parameters = MappingProxyType({"uses_market_trend": ParameterSpec(type=bool)})

    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        """시장 흐름을 쓰면 종목군 전체의 통계량이 꼭 하나, 아니면 없어야 한다."""
        _require_columns(
            self.name, columns, universe_count=1 if params["uses_market_trend"] else 0
        )

    def fit(self, examples: TrainingExamples, params: Parameters, seed: int) -> FittedModel:
        """날마다의 평균과, 평균을 뺀 나머지를 따로 배운다."""
        averages = [statistics.fmean(day.targets) for day in examples.days]
        uses_trend = bool(params["uses_market_trend"])
        features = [
            day.features.universe_values[0] if uses_trend else 0.0 for day in examples.days
        ]
        return RankLinearFit(
            _fit_coefficients(
                examples,
                (
                    [value - average for value in day.targets]
                    for day, average in zip(examples.days, averages, strict=True)
                ),
            ),
            fit_universe_return(
                features, averages, uses_trend=uses_trend, horizon_days=examples.horizon_days
            ),
        )

    def load(self, files: Mapping[str, bytes]) -> FittedModel:
        """계수 파일에서 다시 만든다."""
        return _load(files, with_average=True)


def _require_columns(name: str, columns: Sequence[Column], *, universe_count: int) -> None:
    scopes = [column.scope for column in columns]
    if ColumnScope.SEQUENCE in scopes:
        raise ValueError(f"{name} cannot use features with many days in one value")
    if ColumnScope.STOCK not in scopes:
        raise ValueError(f"{name} needs at least one feature per stock")
    if scopes.count(ColumnScope.UNIVERSE) != universe_count:
        raise ValueError(
            f"{name} uses {universe_count} features of the whole universe with these params, "
            f"got {scopes.count(ColumnScope.UNIVERSE)}"
        )


def _scores(day: FeatureDay) -> list[list[float]]:
    return [rank_scores(column) for column in zip(*day.stock_rows, strict=True)]


def _fit_coefficients(
    examples: TrainingExamples, targets: Iterable[Sequence[float]]
) -> dict[str, float]:
    names = [column.name for column in examples.columns if column.scope is ColumnScope.STOCK]
    return fit_rank_coefficients(
        names,
        (
            (_scores(day.features), target)
            for day, target in zip(examples.days, targets, strict=True)
        ),
    )


def _load(files: Mapping[str, bytes], *, with_average: bool) -> RankLinearFit:
    if set(files) != {_FILE}:
        raise ValueError(f"files must be [{_FILE!r}], got {sorted(files)}")
    document = json.loads(files[_FILE].decode("utf-8"))
    if not isinstance(document, dict) or set(document) != {"coefficients", "universe_return"}:
        raise ValueError(f"{_FILE} has wrong keys")
    coefficients, average = document["coefficients"], document["universe_return"]
    if not isinstance(coefficients, dict) or not coefficients:
        raise ValueError("coefficients must be a JSON object with values")
    if with_average != isinstance(average, dict):
        raise ValueError("universe_return does not match the architecture")
    return RankLinearFit(
        {name: require_real(value, name) for name, value in coefficients.items()},
        UniverseReturnFit(**average) if with_average else None,
    )


register_part(RankLinear())
register_part(RankLinearWithAverage())
