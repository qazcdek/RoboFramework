"""학습 자료로 맞추는 통계량을 실험에 넣고 학습, 예측, 저장하는 테스트.

@doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
"""

import json
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

import pytest

from roboframework.market import Market
from roboframework.models import (
    Experiment,
    ModelFileError,
    Observation,
    compute_experiment_features,
    experiment_from_json,
    load_experiment_model,
    save_experiment_model,
    train_experiment,
)
from roboframework.models.fitted_features import (
    add_fitted_columns,
    fitted_from_bytes,
    fitted_to_bytes,
)

from .test_experiment_model import DAYS, END, RATES, START, Series, _series

PAIR = {
    "name": "pair_deviation",
    "params": {"first": "volatility_60d", "second": "return_21d", "form": "target_distance"},
}
COLUMN = "pair_target_distance_return_21d_vs_volatility_60d"


@pytest.fixture(scope="module")
def series() -> Series:
    """함께 쓰는 가짜 시세.

    @doc: knowledge/semantic/design/Models.md#9-테스트
    """
    return _series()


@pytest.fixture
def paired(experiment_document: dict[str, Any]) -> Experiment:
    """기본 실험에 쌍 하나를 더하고 선형 구조로 둔 것.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """
    document = dict(experiment_document)
    document["features"] = [*experiment_document["features"], PAIR]
    document["architecture"] = {"name": "rank_linear", "params": {}}
    return experiment_from_json(json.dumps(document))


def _observation(experiment: Experiment, series: Series, day: date) -> Observation:
    rows = compute_experiment_features(experiment, DAYS, series, [day], rates=RATES)[day]
    as_of = datetime.combine(day, time(20, 30), tzinfo=Market.KR.timezone)
    return Observation(as_of=as_of, features=rows)


class TestExperiment:
    """Experiment: 맞추는 통계량의 부모와 열.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """

    def test_columns(self, paired: Experiment) -> None:
        assert COLUMN in [column.name for column in paired.columns]
        assert COLUMN not in [column.name for column in paired.observed_columns]
        assert [choice.name for choice in paired.fitted_features] == ["pair_deviation"]
        assert all(choice.name != "pair_deviation" for choice in paired.computed_features)
        assert paired.window == 147

    def test_reversed_parents_are_the_same_experiment(
        self, paired: Experiment, experiment_document: dict[str, Any]
    ) -> None:
        document = dict(experiment_document)
        reversed_pair = {
            "name": "pair_deviation",
            "params": {"first": "return_21d", "second": "volatility_60d", "form": "target_distance"},
        }
        document["features"] = [*experiment_document["features"], reversed_pair]
        document["architecture"] = {"name": "rank_linear", "params": {}}
        assert experiment_from_json(json.dumps(document)).id == paired.id

    @pytest.mark.parametrize("parent", ["return_63d", COLUMN])
    def test_rejects_missing_parent(
        self, experiment_document: dict[str, Any], parent: str
    ) -> None:
        document = dict(experiment_document)
        document["features"] = [
            *experiment_document["features"],
            PAIR,
            {"name": "pair_deviation", "params": {"first": "return_21d", "second": parent,
                                                  "form": "prediction_gap"}},
        ]
        with pytest.raises(ValueError, match="needs the column"):
            experiment_from_json(json.dumps(document))


class TestTrainAndPredict:
    """train_experiment와 ExperimentModel: 학습 구간으로만 맞추고 예측할 때 다시 맞추지 않음.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """

    def test_fitted_once_and_reused(self, paired: Experiment, series: Series) -> None:
        model = train_experiment(paired, DAYS, series, start=START, end=END, version="1.0.0",
                                 rates=RATES)
        assert set(model.fitted_features) == {COLUMN}
        assert set(model.fitted_features[COLUMN]) == {"first_slope", "second_slope"}
        assert COLUMN not in model.manifest.features
        day = DAYS[250]
        forecast = model.predict(_observation(paired, series, day))
        assert len(forecast.predictions) > 0
        # 학습 구간 뒤의 시세가 바뀌어도 맞춘 숫자는 같다.
        changed = train_experiment(
            paired, DAYS, _series(changed_after=251), start=START, end=END, version="1.0.0",
            rates=RATES,
        )
        assert changed.fitted_features == model.fitted_features

    def test_rejects_wrong_fitted_columns(self, paired: Experiment, series: Series) -> None:
        model = train_experiment(paired, DAYS, series, start=START, end=END, version="1.0.0",
                                 rates=RATES)
        from roboframework.models import ExperimentModel

        with pytest.raises(ValueError, match="fitted_features must have"):
            ExperimentModel(
                experiment=paired, fitted=model.fitted, manifest=model.manifest,
                fitted_features={},
            )

    def test_add_columns_keeps_other_values(self, paired: Experiment, series: Series) -> None:
        model = train_experiment(paired, DAYS, series, start=START, end=END, version="1.0.0",
                                 rates=RATES)
        from roboframework.models.experiment_model import _to_feature_day

        rows = _observation(paired, series, DAYS[250]).features
        _, day = _to_feature_day(paired.observed_columns, rows)
        full = add_fitted_columns(paired, day, model.fitted_features)
        assert full.columns == paired.columns
        names = [column.name for column in paired.columns]
        for name in ("return_21d", "volatility_60d"):
            assert full.stock_column(name) == day.stock_column(name)
        assert len(full.stock_column(COLUMN)) == len(day.stock_rows)
        assert len(names) == len(full.stock_rows[0])


class TestFile:
    """fitted_features.json의 저장과 읽기.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    """

    def test_round_trip(self, tmp_path: Path, paired: Experiment, series: Series) -> None:
        model = train_experiment(paired, DAYS, series, start=START, end=END, version="1.0.0",
                                 rates=RATES)
        save_experiment_model(model, tmp_path / "model")
        assert (tmp_path / "model" / "model" / "fitted_features.json").is_file()
        loaded = load_experiment_model(tmp_path / "model")
        assert loaded.fitted_features == model.fitted_features
        observation = _observation(paired, series, DAYS[250])
        assert loaded.predict(observation) == model.predict(observation)

    def test_bytes(self, paired: Experiment) -> None:
        fitted = {COLUMN: {"first_slope": 0.08, "second_slope": 0.04}}
        assert fitted_from_bytes(fitted_to_bytes(fitted), paired) == fitted
        with pytest.raises(ValueError, match="must have"):
            fitted_from_bytes(fitted_to_bytes({"other": {"a": 1.0}}), paired)
        with pytest.raises(ValueError, match="finite"):
            fitted_from_bytes(
                fitted_to_bytes(fitted).replace(b"0.08", b"NaN"), paired
            )

    def test_missing_file_is_model_file_error(
        self, tmp_path: Path, paired: Experiment, series: Series
    ) -> None:
        model = train_experiment(paired, DAYS, series, start=START, end=END, version="1.0.0",
                                 rates=RATES)
        save_experiment_model(model, tmp_path / "model")
        (tmp_path / "model" / "model" / "fitted_features.json").unlink()
        with pytest.raises(ModelFileError):
            load_experiment_model(tmp_path / "model")
