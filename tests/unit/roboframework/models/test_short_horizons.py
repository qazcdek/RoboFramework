"""1거래일과 5거래일 예측의 학습부터 예측까지와, 옛 실험이 바뀌지 않았는지의 테스트.

@doc: knowledge/semantic/design/Models.md#15-짧은-예측-기간
@doc: knowledge/semantic/design/Features.md#88-1일과-5일-예측의-실험-예
"""

import json
import math
import random
import re
from collections.abc import Callable
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import ColumnScope, DailySeries, ExampleDay, TrainingExamples
from roboframework.features.future import compute_future_open_returns, compute_future_returns
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Experiment,
    ExperimentError,
    Observation,
    TopEqualWeightPolicy,
    compute_experiment_features,
    compute_experiment_future_returns,
    experiment_from_json,
    train_experiment,
)

type Document = dict[str, Any]
type Series = dict[Instrument, DailySeries]

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(260)]
RATES = {day: Decimal("3.5") for day in DAYS}
END = 239
PERIOD: dict[str, Any] = {"start": DAYS[146], "end": DAYS[END], "version": "1.0.0"}
LINEAR = {"name": "rank_linear_with_average", "params": {"uses_market_trend": False}}
TREES = {
    "name": "boosted_trees",
    "params": {
        "depth": 2,
        "feature_share": 1.0,
        "l2": 1.0,
        "learning_rate": 0.1,
        "max_trees": 20,
        "min_rows_per_leaf": 20,
        "row_share": 1.0,
    },
}


def _series(changes: Callable[[int], int] = lambda position: 1, *, full_bars: bool = True) -> Series:
    """종목 30개. changes는 그날의 시가에 곱할 값이다. 시가만 바뀌고 종가는 같다."""
    rng = random.Random(11)
    series = {}
    for number in range(30):
        price, opens, closes, volumes = 100_000.0, [], [], []
        for position in range(len(DAYS)):
            opened = round(price * (1 + rng.gauss(0, 0.005)))
            price *= 1 + rng.gauss(0.0005, 0.02)
            # 종목마다 다르게 바꿔야 종목의 몫도 달라진다.
            opens.append(Decimal(opened + (changes(position) - 1) * number * 1_000))
            closes.append(Decimal(round(price)))
            volumes.append(Decimal(rng.randrange(100, 9_000)))
        bars = {
            "opens": opens,
            "highs": [max(pair) + 1 for pair in zip(opens, closes, strict=True)],
            "lows": [min(pair) - 1 for pair in zip(opens, closes, strict=True)],
        }
        stock = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        series[stock] = DailySeries(
            days=DAYS,
            closes=closes,
            volumes=volumes,
            share_factors=[Fraction(1)] * len(DAYS),
            **(bars if full_bars else {}),
        )
    return series


def _load(
    document: Document,
    horizon: int,
    *,
    target: str = "forward_open_return",
    architecture: Document = LINEAR,
    is_calibrated: bool = False,
) -> Experiment:
    changes: Document = {
        "target": {"name": target, "params": {"horizon_days": horizon}},
        "architecture": architecture,
    }
    if is_calibrated:
        changes["calibration"] = {"name": "evidence"}
    return experiment_from_json(json.dumps(document | changes))


def _predict(experiment: Experiment, series: Series, **period: Any) -> list[float]:
    model = train_experiment(experiment, DAYS, series, rates=RATES, **PERIOD | period)
    return _values(model, series, DAYS[250])


def _values(model: Any, series: Series, day: date) -> list[float]:
    rows = compute_experiment_features(model.experiment, DAYS, series, [day], rates=RATES)
    as_of = datetime.combine(day, time(20, 30), tzinfo=Market.KR.timezone)
    forecast = model.predict(Observation(as_of=as_of, features=rows[day]))
    return [
        forecast.predictions[stock].value
        for stock in sorted(forecast.predictions, key=lambda stock: stock.symbol)
    ]


class TestDays:
    """Experiment.horizon_days와 answer_days.

    @doc: knowledge/semantic/design/Models.md#151-들고-있는-날과-정답까지의-날
    """

    @pytest.mark.parametrize("horizon", [1, 5, 20])
    def test_only_the_open_target_needs_one_more_day(
        self, experiment_document: Document, horizon: int
    ) -> None:
        from_open = _load(experiment_document, horizon)
        assert (from_open.horizon_days, from_open.answer_days) == (horizon, horizon + 1)
        assert from_open.uses_full_bars
        assert from_open.is_tradable
        assert from_open.prediction_name == f"forward_risk_premium_{horizon}d"
        from_close = _load(experiment_document, horizon, target="forward_return")
        assert (from_close.horizon_days, from_close.answer_days) == (horizon, horizon)
        assert not from_close.uses_full_bars
        assert from_open.id != from_close.id

    def test_lengths_must_cover_the_answer(self, experiment_document: Document) -> None:
        experiment_document["periods"] = {"training_days": 54, "validation_days": 7}
        assert _load(experiment_document, 5, is_calibrated=True).answer_days == 6
        experiment_document["periods"]["training_days"] = 53
        with pytest.raises(ExperimentError, match="at least 54, got 53"):
            _load(experiment_document, 5, is_calibrated=True)
        experiment_document["periods"]["validation_days"] = 6
        with pytest.raises(ExperimentError, match="more than the 6 days"):
            _load(experiment_document, 5)

    def test_examples_default_to_the_horizon(self) -> None:
        days: tuple[ExampleDay, ...] = ()
        assert TrainingExamples(columns=(), horizon_days=5, days=days).answer_days == 5
        with pytest.raises(ValueError, match="at least horizon_days"):
            TrainingExamples(columns=(), horizon_days=5, answer_days=4, days=days)


class TestOldExperiments:
    """짧은 예측 기간을 더하기 전에 적어 둔 실험 ID와 예측값.

    @doc: knowledge/semantic/design/Models.md#151-들고-있는-날과-정답까지의-날
    """

    @pytest.mark.parametrize(
        ("horizon", "is_calibrated", "expected"),
        [
            (
                20,
                False,
                (
                    "0dfad0245a0359e63d78368f3be5b404f7413f310fce378fa0353e249d2ea4b4",
                    0.021149549449882413,
                    0.016629856026898586,
                    0.03249258317446653,
                ),
            ),
            (
                5,
                False,
                (
                    "541f777e8fbe9273ae49759c12a098f4f2b70d611765f7c9e3fa3de92e3055f7",
                    0.007556685944597651,
                    0.002141339884569998,
                    0.012881192975656083,
                ),
            ),
            (
                5,
                True,
                (
                    "32e2423a452e69ca3fad24c72278a654cfc14ce6a8701b93cb8852b5e608949e",
                    0.004308386515383974,
                    0.003393592650949535,
                    0.0043083866877977675,
                ),
            ),
        ],
    )
    def test_same_id_and_predictions(
        self,
        experiment_document: Document,
        horizon: int,
        is_calibrated: bool,
        expected: tuple[str, float, float, float],
    ) -> None:
        experiment = _load(
            experiment_document, horizon, target="forward_return", is_calibrated=is_calibrated
        )
        assert experiment.id == expected[0]
        values = _predict(experiment, _series(full_bars=False))
        assert values[:3] == pytest.approx(expected[1:], rel=1e-9, abs=1e-12)


class TestShortExperiments:
    """1일과 5일 실험의 학습부터 예측까지.

    @doc: knowledge/semantic/design/Models.md#152-기간이-짧을-때-달라지는-것
    """

    @pytest.mark.parametrize("horizon", [1, 5])
    @pytest.mark.parametrize("architecture", [LINEAR, pytest.param(TREES, marks=pytest.mark.xgboost_process)])
    @pytest.mark.parametrize("is_calibrated", [False, True])
    def test_training_uses_every_answer_inside_the_period_and_nothing_after(
        self,
        experiment_document: Document,
        horizon: int,
        architecture: Document,
        is_calibrated: bool,
    ) -> None:
        experiment = _load(
            experiment_document, horizon, architecture=architecture, is_calibrated=is_calibrated
        )
        model = train_experiment(experiment, DAYS, _series(), rates=RATES, **PERIOD)
        day_count = END - 146 + 1 - (horizon + 1)
        assert model.manifest.evaluations[0].metrics["day_count"] == day_count
        if model.calibration is not None:
            assert model.calibration.market.sample_count == day_count / horizon
            assert model.calibration.stock.block_count == day_count // horizon
        later = _series(lambda position: 2 if position > END else 1)
        other = train_experiment(experiment, DAYS, later, rates=RATES, **PERIOD)
        assert other.fitted.to_files() == model.fitted.to_files()
        assert other.calibration == model.calibration
        # 마지막 정답은 학습 마지막 날의 시가다.
        last = _series(lambda position: 2 if position == END else 1)
        changed = train_experiment(experiment, DAYS, last, rates=RATES, **PERIOD)
        assert changed.fitted.to_files() != model.fitted.to_files()
        values = _values(model, _series(), DAYS[250])
        assert len(values) == 30
        assert all(map(math.isfinite, values))

    def test_policy_and_manifest_take_one_day(self, experiment_document: Document) -> None:
        series = _series()
        model = train_experiment(_load(experiment_document, 1), DAYS, series, **PERIOD)
        assert model.manifest.features[-1] == "risk_free_return_1d"
        assert model.manifest.holding_period.maximum == timedelta(days=1)
        rows = compute_experiment_features(
            model.experiment, DAYS, series, [DAYS[250]], rates=RATES
        )[DAYS[250]]
        as_of = datetime.combine(DAYS[250], time(20, 30), tzinfo=Market.KR.timezone)
        observation = Observation(as_of=as_of, features=rows)
        policy = TopEqualWeightPolicy(horizon_days=1)
        assert policy.decide(observation, model.predict(observation)).weights

    def test_answers_follow_the_target(self, experiment_document: Document) -> None:
        series = _series()
        universes = {DAYS[200]: list(series)}
        for name, compute in (
            ("forward_return", compute_future_returns),
            ("forward_open_return", compute_future_open_returns),
        ):
            experiment = _load(experiment_document, 5, target=name)
            assert compute_experiment_future_returns(
                experiment, DAYS, series, universes
            ) == compute(DAYS, series, universes, horizon_days=5)
        with pytest.raises(ValueError, match="need opens"):
            train_experiment(
                _load(experiment_document, 5), DAYS, _series(full_bars=False), **PERIOD
            )

    @pytest.mark.parametrize("horizon", [1, 5])
    def test_example_files_of_the_design(self, horizon: int) -> None:
        design = Path(__file__).parents[4] / "knowledge/semantic/design/Features.md"
        section = design.read_text(encoding="utf-8").split("\n### 8.8 ")[1].split("\n## ")[0]
        examples = [
            experiment_from_json(text)
            for text in re.findall(r"```json\n(.*?)```", section, flags=re.DOTALL)
        ]
        (experiment,) = (one for one in examples if one.horizon_days == horizon)
        assert (experiment.horizon_days, experiment.answer_days) == (horizon, horizon + 1)
        assert all(column.scope is ColumnScope.STOCK for column in experiment.columns)
        # 연구 설정의 간격(210일) 안에 든다.
        assert experiment.window + experiment.answer_days <= 210
        values = _predict(experiment, _series())
        assert len(set(values)) > 1
