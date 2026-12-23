"""알파 쌍의 계산과 학습 자료로 맞추는 통계량 pair_deviation 테스트.

@doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
"""

import math
import random

import pytest

from roboframework.features import (
    Column,
    ColumnScope,
    ExampleDay,
    FeatureDay,
    FittedFeature,
    PairForm,
    PartKind,
    TrainingExamples,
    find_part,
    pair_values,
    standard_ranks,
)


class TestStandardRanks:
    """standard_ranks: 순위를 평균 0, 표준편차 1로.

    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """

    def test_mean_zero_spread_one_and_ties(self) -> None:
        scores = standard_ranks([3.0, 1.0, 2.0, 2.0, 10.0])
        assert math.fsum(scores) == pytest.approx(0)
        assert math.fsum(value * value for value in scores) / 5 == pytest.approx(1)
        assert scores[2] == scores[3]
        assert scores[1] < scores[2] < scores[0] < scores[4]

    def test_degenerate(self) -> None:
        assert standard_ranks([]) == []
        assert standard_ranks([1.0]) == [0.0]
        assert standard_ranks([2.0, 2.0, 2.0]) == [0.0, 0.0, 0.0]


class TestPairValues:
    """pair_values: 세 모양의 식.

    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """

    def test_forms(self) -> None:
        first, second = [1.0, -1.0], [0.5, 2.0]
        size = math.hypot(0.08, 0.04)
        gap = pair_values(PairForm.PREDICTION_GAP, 0.08, 0.04, first, second)
        assert gap == pytest.approx([(0.08 - 0.02) / size, (-0.08 - 0.08) / size])
        distance = pair_values(PairForm.PREDICTION_DISTANCE, 0.08, 0.04, first, second)
        assert distance == pytest.approx([abs(value) for value in gap])
        target = pair_values(PairForm.TARGET_DISTANCE, 0.08, 0.04, first, second)
        assert target == pytest.approx([abs(0.04 - 0.04) / size, abs(0.16 + 0.04) / size])

    def test_rejects_zero_slopes_and_uneven_rows(self) -> None:
        with pytest.raises(ValueError, match="both slopes"):
            pair_values(PairForm.PREDICTION_GAP, 0.0, 0.0, [1.0], [1.0])
        with pytest.raises(ValueError, match="same rows"):
            pair_values(PairForm.PREDICTION_GAP, 1.0, 0.0, [1.0], [1.0, 2.0])


def _examples(answer_weight: float = 1.0) -> TrainingExamples:
    rng = random.Random(3)
    columns = (Column("return_21d", ColumnScope.STOCK), Column("volatility_60d", ColumnScope.STOCK))
    days = []
    for _ in range(30):
        rows = tuple((rng.gauss(0, 1), rng.gauss(0, 1)) for _ in range(20))
        targets = tuple(answer_weight * row[0] + 0.3 * row[1] + rng.gauss(0, 0.5) for row in rows)
        day = FeatureDay(columns=columns, stock_rows=rows, universe_values=())
        days.append(ExampleDay(features=day, targets=targets))
    return TrainingExamples(columns=columns, horizon_days=5, days=tuple(days))


class TestPairDeviation:
    """pair_deviation 부품.

    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """

    PART = find_part(PartKind.FEATURE, "pair_deviation")

    def test_is_fitted_feature_with_sorted_parents(self) -> None:
        assert isinstance(self.PART, FittedFeature)
        params = self.PART.normalize(
            {"first": "volatility_60d", "second": "return_21d", "form": "prediction_gap"}
        )
        assert self.PART.parents(params) == ("return_21d", "volatility_60d")
        assert self.PART.column(params) == "pair_prediction_gap_return_21d_vs_volatility_60d"
        assert self.PART.window(params) == 1

    @pytest.mark.parametrize(
        "params",
        [
            {"first": "a", "second": "a", "form": "prediction_gap"},
            {"first": "A", "second": "b", "form": "prediction_gap"},
            {"first": "a", "second": "b", "form": "sideways"},
            {"first": "a", "second": "b"},
        ],
    )
    def test_rejects_bad_params(self, params: dict[str, str]) -> None:
        with pytest.raises(ValueError):
            self.PART.normalize(params)

    def test_fit_and_apply(self) -> None:
        params = self.PART.normalize(
            {"first": "return_21d", "second": "volatility_60d", "form": "prediction_distance"}
        )
        examples = _examples()
        fitted = self.PART.fit(examples, params)
        assert set(fitted) == {"first_slope", "second_slope"}
        assert fitted["first_slope"] > fitted["second_slope"] > 0
        day = examples.days[0].features
        values = self.PART.apply(day, fitted, params)
        expected = pair_values(
            PairForm.PREDICTION_DISTANCE,
            fitted["first_slope"],
            fitted["second_slope"],
            standard_ranks(day.stock_column("return_21d")),
            standard_ranks(day.stock_column("volatility_60d")),
        )
        assert list(values) == expected

    def test_both_slopes_zero(self) -> None:
        params = self.PART.normalize(
            {"first": "return_21d", "second": "volatility_60d", "form": "prediction_gap"}
        )
        columns = (Column("return_21d", ColumnScope.STOCK), Column("volatility_60d", ColumnScope.STOCK))
        day = FeatureDay(
            columns=columns, stock_rows=((1.0, 1.0), (1.0, 1.0)), universe_values=()
        )
        examples = TrainingExamples(
            columns=columns, horizon_days=5, days=(ExampleDay(features=day, targets=(0.1, 0.2)),)
        )
        with pytest.raises(ValueError, match="both slopes"):
            self.PART.fit(examples, params)
