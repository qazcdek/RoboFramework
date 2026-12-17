"""실험대로 학습한 모델의 학습, 예측, 저장 테스트.

@doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
"""

import hashlib
import json
import math
import random
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import (
    DailySeries,
    FeatureDay,
    PartKind,
    compute_features,
    find_part,
)
from roboframework.features.future import compute_future_returns
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Experiment,
    ExperimentModel,
    FittedModel,
    Forecast,
    ModelError,
    ModelFileError,
    Observation,
    TopEqualWeightPolicy,
    compute_experiment_features,
    correlate_predictions,
    experiment_from_json,
    load_experiment_model,
    measure_rank_correlation,
    save_experiment_model,
    train_experiment,
    train_rank_linear_model,
    train_risk_premium_model,
)

type Series = dict[Instrument, DailySeries]

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(300)]
RATES = {day: Decimal("3.5") for day in DAYS}
START, END = DAYS[146], DAYS[249]


def _series(changed_after: int | None = None) -> Series:
    """분할과 거래정지가 섞인 종목 30개. changed_after 뒤의 값은 다르게 만들 수 있다."""
    rng = random.Random(11)
    series = {}
    for number in range(30):
        price, closes, volumes = 100_000.0, [], []
        for position in range(len(DAYS)):
            price *= 1 + rng.gauss(0.0005, 0.02)
            halted = number % 6 == 0 and 160 <= position < 170
            later = changed_after is not None and position > changed_after
            closes.append(None if halted else Decimal(round(price * (1 + later * number))))
            volumes.append(None if halted else Decimal(rng.randrange(100, 9_000)))
        stock = Instrument(
            market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
        )
        series[stock] = DailySeries(
            days=DAYS,
            closes=closes,
            volumes=volumes,
            share_factors=[
                Fraction(2) if number % 7 == 0 and position == 200 else Fraction(1)
                for position in range(len(DAYS))
            ],
        )
    return series


def _forecast(model: Any, rows: Mapping[Instrument, Mapping[str, float]], day: date) -> Forecast:
    as_of = datetime.combine(day, time(20, 30), tzinfo=Market.KR.timezone)
    return model.predict(Observation(as_of=as_of, features=rows))


@pytest.fixture
def experiment(experiment_document: dict[str, Any]) -> Experiment:
    """지금의 기본 설정을 적은 실험.

    @doc: knowledge/semantic/design/Models.md#112-실험-파일
    """
    return experiment_from_json(json.dumps(experiment_document))


@pytest.fixture(scope="module")
def series() -> Series:
    """테스트 사이에 바꾸지 않고 함께 쓰는 가짜 시세.

    @doc: knowledge/semantic/design/Models.md#9-테스트
    """
    return _series()


class TestMigration:
    """옛 선형 모델 셋과 새 구조의 예측이 같다.

    @doc: knowledge/semantic/design/Models.md#1111-필요한-변경과-만드는-순서
    """

    @pytest.mark.parametrize("case", ["average", "trend", "excess"])
    def test_same_coefficients_predictions_and_choices(
        self, experiment_document: dict[str, Any], series: Series, case: str
    ) -> None:
        period = {"start": START, "end": END, "version": "1.0.0"}
        if case == "excess":
            experiment_document["target"]["name"] = "forward_excess_return"
            experiment_document["architecture"] = {"name": "rank_linear", "params": {}}
            old = train_rank_linear_model(DAYS, series, **period)
        else:
            if case == "trend":
                experiment_document["architecture"]["params"]["uses_market_trend"] = True
                experiment_document["features"].append(
                    {"name": "universe_return", "params": {"days": 126}}
                )
            old = train_risk_premium_model(
                DAYS, series, rates=RATES, uses_market_trend=case == "trend", **period
            )
        experiment = experiment_from_json(json.dumps(experiment_document))
        new = train_experiment(experiment, DAYS, series, **period)
        for name, value in old.coefficients.items():
            assert math.isclose(new.fitted.coefficients[name], value, rel_tol=1e-9)
        days = DAYS[250:280]
        old_rows = compute_features(DAYS, series, days, rates=RATES)
        new_rows = compute_experiment_features(experiment, DAYS, series, days, rates=RATES)
        policy = TopEqualWeightPolicy(count=5)
        for day in days:
            before = _forecast(old, old_rows[day], day)
            after = _forecast(new, new_rows[day], day)
            assert after.prediction_name == before.prediction_name
            assert set(after.predictions) == set(before.predictions)
            for stock, prediction in before.predictions.items():
                assert math.isclose(
                    after.predictions[stock].value, prediction.value, rel_tol=1e-9, abs_tol=1e-12
                )
            if case != "excess":
                observation = Observation(as_of=before.as_of, features=new_rows[day])
                chosen = policy.decide(observation, after)
                assert chosen == policy.decide(observation, before)

    def test_correlation_matches(self, experiment: Experiment, series: Series) -> None:
        old = train_risk_premium_model(
            DAYS, series, rates=RATES, start=START, end=END, version="1.0.0"
        )
        expected = measure_rank_correlation(
            old, DAYS, series, start=DAYS[250], end=DAYS[290], rates=RATES
        )
        model = train_experiment(experiment, DAYS, series, start=START, end=END, version="1.0.0")
        rows = compute_experiment_features(experiment, DAYS, series, DAYS[250:271], rates=RATES)
        predictions = {
            day: {s: p.value for s, p in _forecast(model, row, day).predictions.items()}
            for day, row in rows.items()
        }
        result = correlate_predictions(predictions, compute_future_returns(DAYS, series, rows))
        assert result.daily == pytest.approx(dict(expected.daily))


class TestTrainExperiment:
    """train_experiment: 학습 기간과 설명서.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """

    def test_values_after_end_change_nothing(
        self, experiment: Experiment, series: Series
    ) -> None:
        period = {"start": START, "end": END, "version": "1.0.0"}
        one = train_experiment(experiment, DAYS, series, **period)
        other = train_experiment(experiment, DAYS, _series(changed_after=249), **period)
        assert one.fitted.to_files() == other.fitted.to_files()
        assert one.manifest == other.manifest
        changed_inside = train_experiment(experiment, DAYS, _series(changed_after=248), **period)
        assert one.fitted.to_files() != changed_inside.fitted.to_files()

    def test_manifest(self, experiment: Experiment, series: Series) -> None:
        model = train_experiment(experiment, DAYS, series, start=START, end=END, version="0.0.3")
        manifest = model.manifest
        assert manifest.name == f"exp-{experiment.id[:12]}"
        assert manifest.version == "0.0.3"
        assert manifest.features[-1] == "risk_free_return_20d"
        assert manifest.data[0].lookback == 147
        assert manifest.holding_period.maximum == timedelta(days=28)
        metrics = manifest.evaluations[0].metrics
        assert metrics["day_count"] == 84
        rows = compute_features(DAYS, series, DAYS[146:230])
        returns = compute_future_returns(DAYS, series, rows)
        means = [sum(row.values()) / len(row) for row in returns.values()]
        assert metrics["average_universe_return"] == pytest.approx(sum(means) / len(means))

    def test_other_horizon(self, experiment_document: dict[str, Any], series: Series) -> None:
        experiment_document["target"]["params"]["horizon_days"] = 5
        experiment = experiment_from_json(json.dumps(experiment_document))
        model = train_experiment(experiment, DAYS, series, start=START, end=END, version="1.0.0")
        assert model.manifest.evaluations[0].metrics["day_count"] == 99
        rows = compute_experiment_features(experiment, DAYS, series, [DAYS[250]], rates=RATES)
        forecast = _forecast(model, rows[DAYS[250]], DAYS[250])
        assert forecast.prediction_name == "forward_risk_premium_5d"
        observation = Observation(as_of=forecast.as_of, features=rows[DAYS[250]])
        assert TopEqualWeightPolicy(horizon_days=5).decide(observation, forecast)
        with pytest.raises(ValueError, match="policy expects"):
            TopEqualWeightPolicy().decide(observation, forecast)

    def test_rejects_wrong_input(self, experiment: Experiment, series: Series) -> None:
        with pytest.raises(ValueError, match="both a universe and an answer"):
            train_experiment(experiment, DAYS, series, start=START, end=DAYS[160], version="1.0.0")
        with pytest.raises(ValueError, match="not be after"):
            train_experiment(experiment, DAYS, series, start=END, end=START, version="1.0.0")
        with pytest.raises(TypeError):
            train_experiment({}, DAYS, series, start=START, end=END, version="1.0.0")
        with pytest.raises(ValueError, match="rates"):
            compute_experiment_features(experiment, DAYS, series, [DAYS[250]])


class _Fixed(FittedModel):
    """받은 하루를 적어 두고 정해 둔 값을 내는 구조."""

    def __init__(self, values: Callable[[FeatureDay], Sequence[float]]) -> None:
        self._values = values
        self.days: list[FeatureDay] = []

    def predict(self, day: FeatureDay) -> Sequence[float]:
        self.days.append(day)
        return self._values(day)

    def to_files(self) -> Mapping[str, bytes]:
        return {"model.pickle": b""}


class TestExperimentModel:
    """ExperimentModel: 예측을 수익률로 되돌리고 무위험 수익률을 뺀다.

    @doc: knowledge/semantic/design/Models.md#113-모델-구조를-더하기
    """

    def _model(
        self,
        experiment: Experiment,
        series: Series,
        values: Callable[[FeatureDay], Sequence[float]],
    ) -> ExperimentModel:
        trained = train_experiment(experiment, DAYS, series, start=START, end=END, version="1.0.0")
        return ExperimentModel(
            experiment=experiment, fitted=_Fixed(values), manifest=trained.manifest
        )

    def test_subtracts_risk_free_return_and_hides_stocks(
        self, experiment: Experiment, series: Series
    ) -> None:
        model = self._model(experiment, series, lambda day: [row[0] for row in day.stock_rows])
        day = DAYS[250]
        rows = compute_experiment_features(experiment, DAYS, series, [day], rates=RATES)[day]
        forecast = _forecast(model, rows, day)
        rate = 0.035 * 28 / 365
        for stock, row in rows.items():
            expected = row["return_126d_skip_21d"] - rate
            assert forecast.predictions[stock].value == pytest.approx(expected)
        # 구조가 받는 줄은 종목 순서가 아니라 값 순서다.
        seen = model.fitted.days[0]
        assert list(seen.stock_rows) == sorted(seen.stock_rows)

    @pytest.mark.parametrize("values", [lambda day: [0.0], lambda day: [math.nan] * 30])
    def test_rejects_wrong_predictions(
        self,
        experiment: Experiment,
        series: Series,
        values: Callable[[FeatureDay], Sequence[float]],
    ) -> None:
        model = self._model(experiment, series, values)
        day = DAYS[250]
        rows = compute_experiment_features(experiment, DAYS, series, [day], rates=RATES)[day]
        with pytest.raises(ModelError):
            _forecast(model, rows, day)

    def test_rejects_manifest_of_other_experiment(
        self, experiment: Experiment, experiment_document: dict[str, Any], series: Series
    ) -> None:
        model = self._model(experiment, series, lambda day: [])
        experiment_document["periods"]["training_days"] = 400
        other = experiment_from_json(json.dumps(experiment_document))
        with pytest.raises(ValueError, match="name"):
            ExperimentModel(experiment=other, fitted=model.fitted, manifest=model.manifest)

    def test_model_file_that_could_run_code_is_not_saved(
        self, tmp_path: Path, experiment: Experiment, series: Series
    ) -> None:
        model = self._model(experiment, series, lambda day: [])
        with pytest.raises(ValueError, match="not allowed"):
            save_experiment_model(model, tmp_path / "model")
        assert list(tmp_path.iterdir()) == []


class TestFolder:
    """save_experiment_model, load_experiment_model: 저장 형식.

    @doc: knowledge/semantic/design/Models.md#116-저장-형식
    """

    @pytest.fixture
    def folder(self, tmp_path: Path, experiment: Experiment, series: Series) -> Path:
        """학습한 모델을 저장한 폴더.

        @doc: knowledge/semantic/design/Models.md#116-저장-형식
        """
        model = train_experiment(experiment, DAYS, series, start=START, end=END, version="1.0.0")
        save_experiment_model(model, tmp_path / "model")
        return tmp_path / "model"

    def test_round_trip(self, folder: Path, experiment: Experiment, series: Series) -> None:
        assert sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*.json")) == [
            "checksums.json",
            "experiment.json",
            "manifest.json",
            "model/coefficients.json",
        ]
        model = train_experiment(experiment, DAYS, series, start=START, end=END, version="1.0.0")
        loaded = load_experiment_model(folder)
        assert loaded.experiment == experiment
        assert loaded.manifest == model.manifest
        day = DAYS[250]
        rows = compute_experiment_features(experiment, DAYS, series, [day], rates=RATES)[day]
        assert _forecast(loaded, rows, day) == _forecast(model, rows, day)
        with pytest.raises(FileExistsError):
            save_experiment_model(model, folder)

    def test_detects_every_changed_byte(self, folder: Path) -> None:
        for path in sorted(folder.rglob("*.json")):
            content = path.read_bytes()
            for position in range(0, len(content), 7):
                changed = bytearray(content)
                changed[position] ^= 1
                path.write_bytes(bytes(changed))
                with pytest.raises(ModelFileError):
                    load_experiment_model(folder)
            path.write_bytes(content)
        load_experiment_model(folder)

    @pytest.mark.parametrize(
        "name", ["checksums.json", "experiment.json", "manifest.json", "model/coefficients.json"]
    )
    def test_detects_missing_and_added_files(self, folder: Path, name: str) -> None:
        added = folder / "model" / "other.json"
        added.write_text("{}")
        with pytest.raises(ModelFileError, match=r"added \['model/other.json'\]"):
            load_experiment_model(folder)
        added.unlink()
        (folder / "empty").mkdir()
        with pytest.raises(ModelFileError, match="empty"):
            load_experiment_model(folder)
        (folder / "empty").rmdir()
        checksums = folder / "checksums.json"
        content = checksums.read_bytes()
        checksums.write_bytes(content + b"\n")
        with pytest.raises(ModelFileError):
            load_experiment_model(folder)
        checksums.write_bytes(content)
        load_experiment_model(folder)
        (folder / name).unlink()
        with pytest.raises(ModelFileError):
            load_experiment_model(folder)

    def test_model_saved_before_devices_were_recorded(self, folder: Path) -> None:
        record = json.loads((folder / "experiment.json").read_bytes())
        assert record.pop("training_device")["device"] == "cpu"
        content = (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode()
        (folder / "experiment.json").write_bytes(content)
        checksums = json.loads((folder / "checksums.json").read_bytes())
        checksums["sha256"]["experiment.json"] = hashlib.sha256(content).hexdigest()
        (folder / "checksums.json").write_text(json.dumps(checksums, indent=2) + "\n")
        assert load_experiment_model(folder).training_device.device == "cpu"

    def test_rejects_other_part_revision(
        self, folder: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(type(find_part(PartKind.FEATURE, "volatility")), "revision", 2)
        with pytest.raises(ModelFileError, match="trained with parts"):
            load_experiment_model(folder)

    def test_missing_folder_and_other_models(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            load_experiment_model(tmp_path / "none")
        with pytest.raises(TypeError):
            save_experiment_model(object(), tmp_path / "other")  # type: ignore[arg-type]


class TestCorrelatePredictions:
    """correlate_predictions: 예측 표의 채점.

    @doc: knowledge/semantic/design/Models.md#1113-다른-패키지가-쓰는-것
    """

    def test_pairs_by_stock_and_reports_undefined_days(self, series: Series) -> None:
        one, two, three = list(series)[:3]
        predictions = {DAYS[0]: {one: 1.0, two: 2.0, three: 3.0}, DAYS[1]: {one: 1.0, two: 1.0}}
        returns = {DAYS[0]: {three: 0.3, one: 0.1, two: 0.2}, DAYS[1]: {one: 0.1, two: 0.2}}
        result = correlate_predictions(predictions, returns)
        assert result.daily == {DAYS[0]: pytest.approx(1.0)}
        assert result.undefined_days == (DAYS[1],)

    def test_rejects_different_days_or_stocks(self, series: Series) -> None:
        one, two = list(series)[:2]
        with pytest.raises(ValueError, match="same days"):
            correlate_predictions({DAYS[0]: {one: 1.0}}, {})
        with pytest.raises(ValueError, match="same instruments"):
            correlate_predictions({DAYS[0]: {one: 1.0}}, {DAYS[0]: {two: 1.0}})

