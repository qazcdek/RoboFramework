"""부스팅 트리 구조와 학습 구간을 네 토막으로 나누기 테스트.

@doc: knowledge/semantic/design/Models.md#123-부스팅-트리
"""

import builtins
import json
import random
import statistics
import subprocess
import sys
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import (
    Column,
    ColumnScope,
    DailySeries,
    ExampleDay,
    FeatureDay,
    TrainingExamples,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    BoostedTrees,
    BoostedTreesFit,
    DeviceError,
    ExperimentError,
    ModelFileError,
    Observation,
    compute_experiment_features,
    experiment_from_json,
    load_experiment_model,
    save_experiment_model,
    train_experiment,
)
from roboframework.models._time_blocks import split_time_blocks

PARAMS: dict[str, int | float] = {
    "depth": 2,
    "feature_share": 1.0,
    "l2": 1.0,
    "learning_rate": 0.1,
    "max_trees": 100,
    "min_rows_per_leaf": 50,
    "row_share": 0.7,
}
COLUMNS = (Column("one", ColumnScope.STOCK), Column("two", ColumnScope.STOCK))


def _examples(day_count: int = 60, *, learnable: bool = True) -> TrainingExamples:
    """정답이 첫 통계량의 위쪽 절반에서만 낮은, 날마다 40종목의 자료."""
    rng = random.Random(7)
    days = []
    for _ in range(day_count):
        rows = tuple(sorted((rng.random(), rng.random()) for _ in range(40)))
        targets = tuple(
            0.02 + (-0.04 if learnable and place >= 20 else 0.0) + rng.gauss(0, 0.02)
            for place in range(len(rows))
        )
        day = FeatureDay(columns=COLUMNS, stock_rows=rows, universe_values=())
        days.append(ExampleDay(features=day, targets=targets))
    return TrainingExamples(columns=COLUMNS, horizon_days=5, days=tuple(days))


def _fit(examples: TrainingExamples, *, seed: int = 0, **changes: float) -> BoostedTreesFit:
    part = BoostedTrees()
    fitted = part.fit(examples, part.normalize(PARAMS | changes), seed)
    assert isinstance(fitted, BoostedTreesFit)
    return fitted


class TestSplitTimeBlocks:
    """split_time_blocks: 네 토막과 그 앞뒤의 간격.

    @doc: knowledge/semantic/design/Models.md#122-표본이-적은-문제
    """

    @pytest.mark.parametrize(("day_count", "horizon"), [(80, 20), (484, 20), (83, 5), (8, 2)])
    def test_every_day_stops_once_and_gaps_are_kept(self, day_count: int, horizon: int) -> None:
        blocks = split_time_blocks(day_count, horizon)
        assert len(blocks) == 4
        assert [day for block in blocks for day in block.stopping] == list(range(day_count))
        for block in blocks:
            first, last = block.stopping[0], block.stopping[-1]
            assert block.learning == tuple(
                day for day in range(day_count) if day < first - horizon or day > last + horizon
            )
            assert len(block.learning) >= horizon
            assert len(block.stopping) >= horizon

    def test_too_few_days(self) -> None:
        with pytest.raises(ValueError, match="at least 80 training days.*takes 20 days.*got 79"):
            split_time_blocks(79, 20)


@pytest.mark.xgboost_process
class TestBoostedTrees:
    """BoostedTrees: 학습, 예측, 저장.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """

    def test_learns_a_step_and_adds_the_average(self) -> None:
        examples = _examples()
        fitted = _fit(examples)
        targets = [value for day in examples.days for value in day.targets]
        average = sum(targets) / len(targets)
        assert fitted.average_return == pytest.approx(average)
        predictions = fitted.predict(examples.days[0].features)
        low, high = predictions[:18], predictions[22:]
        # 위아래가 평평하고 가운데서 꺾인다. 직선이면 안쪽과 바깥쪽이 크게 다르다.
        assert sum(low) / len(low) == pytest.approx(average + 0.02, abs=0.004)
        assert sum(high) / len(high) == pytest.approx(average - 0.02, abs=0.004)
        assert max(low) - min(low) < 0.01
        assert all(1 <= model.tree_count <= 100 for model in fitted.models)

    def test_stops_early_without_anything_to_learn(self) -> None:
        fitted = _fit(_examples(learnable=False), max_trees=500)
        assert all(1 <= model.tree_count < 100 for model in fitted.models)

    def test_seed_and_input_decide_the_files(self) -> None:
        examples = _examples()
        files = _fit(examples).to_files()
        assert _fit(examples).to_files() == files
        other = _fit(examples, seed=1).to_files()
        # 이웃한 씨앗의 실험이 같은 모델을 나눠 갖지 않는다.
        trees = {name: content for name, content in files.items() if name != "training.json"}
        assert not set(trees.values()) & set(other.values())
        _fit(examples, seed=2**32 - 1)

    def test_round_trip_and_wrong_files(self) -> None:
        examples = _examples()
        fitted = _fit(examples)
        files = dict(fitted.to_files())
        assert sorted(files) == ["training.json", *(f"trees-{number}.json" for number in range(4))]
        loaded = BoostedTrees().load(files)
        for day in examples.days[:5]:
            assert loaded.predict(day.features) == fitted.predict(day.features)
        assert loaded.to_files() == files
        one_feature = json.loads(files["training.json"]) | {"features": ["one"]}
        for name, content in [
            ("trees-1.json", b""),
            ("trees-1.json", b"{}"),
            ("trees-1.json", b"[]"),
            ("trees-1.json", files["trees-1.json"][:-20]),
            ("training.json", b"{}"),
            ("training.json", json.dumps(one_feature).encode()),
        ]:
            with pytest.raises(ValueError):
                BoostedTrees().load(files | {name: content})
        del files["trees-3.json"]
        with pytest.raises(ValueError, match="files must be"):
            BoostedTrees().load(files)

    def test_rejects_what_it_cannot_use(self) -> None:
        examples = _examples()
        with pytest.raises(ValueError, match="min_rows_per_leaf is too large"):
            _fit(examples, min_rows_per_leaf=20_000)
        same = replace(
            examples,
            days=tuple(replace(day, targets=(0.01,) * len(day.targets)) for day in examples.days),
        )
        with pytest.raises(ValueError, match="answers may all be the same"):
            _fit(same)
        with pytest.raises(ValueError, match="at least 20 training days"):
            _fit(_examples(19))
        part = BoostedTrees()
        shared = Column("shared", ColumnScope.UNIVERSE)
        path = Column("path", ColumnScope.SEQUENCE, 5)
        for columns in ((), (shared,), (*COLUMNS, path)):
            with pytest.raises(ValueError, match="per stock"):
                part.check_columns(columns, PARAMS)
        part.check_columns((*COLUMNS, shared), PARAMS)
        with pytest.raises(ValueError, match="depth"):
            part.normalize(PARAMS | {"depth": 7})
        other = FeatureDay(columns=COLUMNS[::-1], stock_rows=((0.1, 0.2),), universe_values=())
        with pytest.raises(ValueError, match="needs columns"):
            _fit(examples).predict(other)


class TestMissingLibrary:
    """XGBoost나 libomp가 없을 때.

    @doc: knowledge/semantic/design/Models.md#126-라이브러리
    """

    @pytest.mark.xgboost_process
    @pytest.mark.parametrize(
        ("error", "message"),
        [
            (ModuleNotFoundError("No module named 'xgboost'"), "uv sync --extra trees"),
            # libomp가 없을 때의 XGBoostError는 ValueError의 하위 클래스다.
            (ValueError("libxgboost.dylib could not be loaded"), "brew install libomp"),
        ],
    )
    def test_says_what_to_install(
        self, monkeypatch: pytest.MonkeyPatch, error: Exception, message: str
    ) -> None:
        examples = _examples()
        files = _fit(examples).to_files()
        real = builtins.__import__

        def fail(name: str, *args: Any, **kwargs: Any) -> Any:
            if name == "xgboost":
                raise error
            return real(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", fail)
        with pytest.raises(ImportError, match=message):
            _fit(examples)
        # 깨진 파일(ValueError)이 아니라 설치 문제로 알린다.
        with pytest.raises(ImportError, match=message):
            BoostedTrees().load(files)

    def test_package_does_not_import_it(self) -> None:
        code = (
            "import sys; sys.modules['xgboost'] = sys.modules['numpy'] = None; "
            "import roboframework.models, roboframework.backtest, roboframework.experiments"
        )
        subprocess.run([sys.executable, "-c", code], check=True)


class TestExperiment:
    """실험 파일로 고른 트리의 학습부터 예측까지.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """

    @pytest.mark.xgboost_process
    def test_train_save_load_predict(
        self, tmp_path: Path, experiment_document: dict[str, Any]
    ) -> None:
        days = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(260)]
        rng = random.Random(3)
        series = {}
        for number in range(30):
            price, closes = 100_000.0, []
            for _ in days:
                price *= 1 + rng.gauss(0.001, 0.01 + number / 1_000)
                closes.append(Decimal(round(price)))
            stock = Instrument(
                market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
            )
            series[stock] = DailySeries(
                days=days,
                closes=closes,
                volumes=[Decimal(rng.randrange(100, 9_000)) for _ in days],
                share_factors=[Fraction(1)] * len(days),
            )
        experiment_document["architecture"] = {"name": "boosted_trees", "params": PARAMS}
        experiment = experiment_from_json(json.dumps(experiment_document))
        period = {"start": days[146], "version": "1.0.0"}
        with pytest.raises(ValueError, match="at least 80 training days"):
            train_experiment(experiment, days, series, end=days[244], **period)
        model = train_experiment(experiment, days, series, end=days[249], **period)
        save_experiment_model(model, tmp_path / "model")
        loaded = load_experiment_model(tmp_path / "model")
        # 장치는 결과에 남고 실험 ID에는 들지 않는다.
        assert loaded.training_device == model.training_device
        assert loaded.training_device.device in ("cpu", "cuda")
        assert f"학습한 장치: {model.training_device.device}" in loaded.manifest.description
        chosen = load_experiment_model(tmp_path / "model", device="cpu")
        assert chosen.inference_device.requested == "cpu"
        assert chosen.training_device == model.training_device
        assert chosen.experiment.id == experiment.id
        with pytest.raises(DeviceError, match="Apple"):
            train_experiment(experiment, days, series, end=days[249], device="mps", **period)
        rates = {day: Decimal("3.5") for day in days}
        rows = compute_experiment_features(experiment, days, series, [days[255]], rates=rates)
        observation = Observation(
            as_of=datetime.combine(days[255], time(20, 30), tzinfo=Market.KR.timezone),
            features=rows[days[255]],
        )
        forecast = model.predict(observation)
        assert loaded.predict(observation) == forecast
        assert forecast.prediction_name == "forward_risk_premium_20d"
        values = [prediction.value for prediction in forecast.predictions.values()]
        rate = 0.035 * 28 / 365
        assert isinstance(model.fitted, BoostedTreesFit)
        # 종목의 몫은 종목군 평균을 크게 바꾸지 않고, 무위험 수익률은 공통 코드가 뺀다.
        assert min(values) < model.fitted.average_return - rate < max(values)
        trees = tmp_path / "model" / "model" / "trees-2.json"
        trees.write_bytes(trees.read_bytes().replace(b"1", b"2", 1))
        with pytest.raises(ModelFileError, match="trees-2.json"):
            load_experiment_model(tmp_path / "model")

    def test_market_column_is_accepted(self, experiment_document: dict[str, Any]) -> None:
        plain = dict(experiment_document)
        plain["architecture"] = {"name": "boosted_trees", "params": PARAMS}
        before = experiment_from_json(json.dumps(plain))
        experiment_document["architecture"] = {"name": "boosted_trees", "params": PARAMS}
        experiment_document["features"] = [
            *experiment_document["features"],
            {"name": "universe_return", "params": {"days": 126}},
        ]
        experiment = experiment_from_json(json.dumps(experiment_document))
        assert "universe_return_126d" in [column.name for column in experiment.columns]
        assert experiment.id != before.id
        # 흐름은 여전히 받지 않는다.
        experiment_document["features"].append(
            {"name": "price_path", "params": {"days": 20}}
        )
        with pytest.raises(ExperimentError, match="per stock"):
            experiment_from_json(json.dumps(experiment_document))


MARKET_COLUMNS = (*COLUMNS, Column("market", ColumnScope.UNIVERSE))


def _market_examples(day_count: int = 80) -> TrainingExamples:
    """시장 지표가 1인 날에만 첫 통계량의 위쪽 절반이 낮은 자료."""
    rng = random.Random(11)
    days = []
    for number in range(day_count):
        market = float(number % 2)
        rows = tuple(sorted((rng.random(), rng.random()) for _ in range(40)))
        targets = tuple(
            0.02 + (-0.04 if market and place >= 20 else 0.0) + rng.gauss(0, 0.01)
            for place in range(len(rows))
        )
        day = FeatureDay(columns=MARKET_COLUMNS, stock_rows=rows, universe_values=(market,))
        days.append(ExampleDay(features=day, targets=targets))
    return TrainingExamples(columns=MARKET_COLUMNS, horizon_days=5, days=tuple(days))


@pytest.mark.xgboost_process
class TestMarketFeatures:
    """시장 전체의 통계량을 그날 모든 줄에 같은 값으로 붙여 배운다.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """

    def test_learns_a_market_condition(self) -> None:
        fitted = _fit(_market_examples())
        assert fitted.market_names == ("market",)
        rows = tuple((place / 40, 0.5) for place in range(40))
        quiet, busy = (
            fitted.predict(
                FeatureDay(columns=MARKET_COLUMNS, stock_rows=rows, universe_values=(value,))
            )
            for value in (0.0, 1.0)
        )
        # 시장 지표가 1이면 위쪽 절반이 아래쪽보다 낮고, 0이면 거의 같다.
        assert statistics.fmean(busy[20:]) < statistics.fmean(busy[:20]) - 0.02
        assert abs(statistics.fmean(quiet[20:]) - statistics.fmean(quiet[:20])) < 0.01

    def test_files_name_the_market_columns(self) -> None:
        fitted = _fit(_market_examples())
        files = fitted.to_files()
        document = json.loads(files["training.json"])
        assert document["market_features"] == ["market"]
        loaded = BoostedTrees().load(files)
        day = _market_examples(1).days[0].features
        assert loaded.predict(day) == fitted.predict(day)
        plain = json.loads(_fit(_examples()).to_files()["training.json"])
        assert "market_features" not in plain

    def test_rejects_other_market_columns(self) -> None:
        fitted = _fit(_market_examples())
        other = FeatureDay(columns=COLUMNS, stock_rows=((0.1, 0.2),), universe_values=())
        with pytest.raises(ValueError, match="market columns"):
            fitted.predict(other)
