"""Chronos-2 추가학습 테스트. 파이프라인은 가짜로 대신하고 아무것도 내려받거나 학습하지 않는다.

@doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
"""

import datetime
import hashlib
import json
import math
import sys
import types
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from roboframework.models import index_foundation
from roboframework.models.index_finetune import (
    ChronosLoraForecaster,
    FinetuneSetting,
    RecordingForecaster,
    choose_setting,
    fold_starts,
    main,
    read_stocks,
    regime_labels,
    regime_scores,
    settings_grid,
)
from roboframework.models.index_forecast import baselines, check_no_peeking, evaluate_forecasters, score_horizon
from roboframework.models.index_foundation import ChronosForecaster, MissingPackageError

pandas = pytest.importorskip("pandas")
pytest.importorskip("numpy")

FIRST = datetime.date(2020, 1, 1)


def trending(count: int) -> tuple[list[datetime.date], list[float]]:
    """하루 0.2%씩 오르며 흔들리는 가짜 종가와 날짜.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    days = [FIRST + datetime.timedelta(days=index) for index in range(count)]
    closes = [100 * math.exp(0.002 * index + 0.003 * math.sin(index * 1.3)) for index in range(count)]
    return days, closes


class FakePipeline:
    """predict_df와 fit을 가진 가짜. 예측은 h번째 날의 로그 종가 = 오늘 + drift·h.

    fit은 받은 첫 계열의 평균 하루 변화를 drift로 배운다. 학습률이 1e-4가 아니면 절반만 배운다.
    learn이 거짓이면 아무것도 배우지 않는다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def __init__(self, drift: float = 0.0, learn: bool = True, calls: list[dict[str, Any]] | None = None) -> None:
        self.drift = drift
        self.learn = learn
        self.calls = calls if calls is not None else []
        self.model = TinyModel(False)

    def fit(self, inputs, prediction_length, **options):  # type: ignore[no-untyped-def]
        series = [list(values) for values in inputs]
        self.calls.append({"series": series, "prediction_length": prediction_length, **options})
        first = series[0]
        drift = (first[-1] - first[0]) / (len(first) - 1) if self.learn else 0.0
        if options["learning_rate"] != 1e-4:
            drift /= 2
        return FakePipeline(drift, self.learn, self.calls)

    def predict_df(self, df, prediction_length, quantile_levels, id_column, timestamp_column, target):  # type: ignore[no-untyped-def]
        rows = []
        for item, part in df.groupby(id_column):
            last = float(part[target].iloc[-1])
            for step in range(1, prediction_length + 1):
                centre = last + self.drift * step
                half = 0.01 * math.sqrt(step) * 1.2815515655446004
                rows.append(
                    {
                        "item_id": item,
                        "timestamp": part[timestamp_column].iloc[-1] + pandas.Timedelta(days=step),
                        "predictions": centre,
                        "0.1": centre - half,
                        "0.9": centre + half,
                    }
                )
        return pandas.DataFrame(rows)


@pytest.fixture(autouse=True)
def fake_peft(monkeypatch: pytest.MonkeyPatch) -> None:
    """peft가 있는 것처럼 둔다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    monkeypatch.setitem(sys.modules, "peft", types.ModuleType("peft"))


def stocks_for(days: list[datetime.date]) -> dict[str, list[tuple[datetime.date, float]]]:
    """지수와 같은 날짜의 종목 둘과, 너무 짧아 빠질 종목 하나.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """
    return {
        "A": [(day, 50 * math.exp(0.001 * i)) for i, day in enumerate(days)],
        "B": [(day, 20 * math.exp(-0.001 * i)) for i, day in enumerate(days)],
        "SHORT": [(day, 10.0) for day in days[-5:]],
    }


class TestGrid:
    """후보와 구간.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def test_grid_and_folds(self) -> None:
        grid = settings_grid()
        assert len(grid) == 9 and grid[0] == FinetuneSetting(data="base")
        assert grid[1].label == "index/steps=200/lr=1e-05"
        assert fold_starts(list(range(300, 700)), 100) == (300, 400, 500, 600)
        # --every 3이어도 구간은 거래일로 센다: 100거래일 이상 지난 첫 예측일이 다음 구간의 첫날.
        assert fold_starts(list(range(300, 700, 3)), 100) == (300, 402, 504, 606)
        with pytest.raises(ValueError):
            fold_starts([1, 2], 0)
        with pytest.raises(ValueError):
            FinetuneSetting(data="index")
        with pytest.raises(ValueError):
            FinetuneSetting(data="other")


class TinyModel:
    """torch 모듈처럼 training과 eval()을 가진 가짜.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def __init__(self, training: bool) -> None:
        self.training = training

    def eval(self) -> "TinyModel":
        self.training = False
        return self


class DropoutPipeline(FakePipeline):
    """fit이 학습 상태의 모델을 돌려주고, 학습 상태면 드롭아웃처럼 예측이 흔들리는 가짜.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def __init__(self, drift: float = 0.0, training: bool = False, **options: Any) -> None:
        super().__init__(drift, **options)
        self.model = TinyModel(training)
        self.draws = 0

    def fit(self, inputs, prediction_length, **options):  # type: ignore[no-untyped-def]
        learned = super().fit(inputs, prediction_length, **options)
        return DropoutPipeline(learned.drift, training=True, calls=self.calls)

    def predict_df(self, df, prediction_length, quantile_levels, id_column, timestamp_column, target):  # type: ignore[no-untyped-def]
        frame = super().predict_df(df, prediction_length, quantile_levels, id_column, timestamp_column, target)
        if self.model.training:
            self.draws += 1
            frame["predictions"] = frame["predictions"] + 0.001 * self.draws
        return frame


class TestEvaluationMode:
    """추가학습한 모델은 평가 상태로 예측한다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def test_repeated_forecasts_are_the_same(self) -> None:
        days, closes = trending(500)
        forecaster = ChronosLoraForecaster(
            DropoutPipeline(training=True),
            starts=fold_starts(list(range(300, 500)), 100),
            days=days,
            grid=settings_grid(("index",), (10,), (1e-4,)),
            validation_days=50,
        )
        first = forecaster.forecast_many([closes[:301], closes[:420]])
        again = forecaster.forecast_many([closes[:301], closes[:420]])
        assert first == again
        model = forecaster._model(closes[:301])
        assert model.pipeline.model.training is False and forecaster.pipeline.model.training is False
        # 학습 상태로 돌려준 모델이 실제로 학습했고(원래 모델이 아님) 엿보기 검사도 통과한다.
        assert forecaster.report()["folds"][0]["chosen"] != "base"
        assert check_no_peeking(forecaster, closes, list(range(300, 500)))

    def test_a_model_that_stays_in_training_mode_stops(self) -> None:
        from roboframework.models.index_finetune import evaluation_mode

        class Stuck:
            training = True

            def eval(self) -> None:
                pass

        pipeline = types.SimpleNamespace(model=Stuck())
        with pytest.raises(ValueError, match="training mode"):
            evaluation_mode(pipeline)
        # 모델을 찾지 못하면(패키지의 이름이 바뀐 경우) 말없이 지나가지 않는다.
        with pytest.raises(ValueError, match="no model"):
            evaluation_mode(types.SimpleNamespace(network=TinyModel(True)))
        with pytest.raises(ValueError, match="no model"):
            evaluation_mode(types.SimpleNamespace(model=object()))


class TestPrecision:
    """fit이 바꾼 torch의 정밀도 설정 셋을 되돌린다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    @staticmethod
    def _torch() -> types.SimpleNamespace:
        backends = types.SimpleNamespace(
            fp32_precision="none",
            cuda=types.SimpleNamespace(matmul=types.SimpleNamespace(fp32_precision="none")),
            cudnn=types.SimpleNamespace(fp32_precision="none"),
        )
        return types.SimpleNamespace(backends=backends, manual_seed=lambda seed: None)

    def test_fit_leaves_the_settings_as_they_were(self, monkeypatch: pytest.MonkeyPatch) -> None:
        torch = self._torch()
        monkeypatch.setitem(sys.modules, "torch", torch)

        class Changing(FakePipeline):
            """라이브러리처럼 셋을 tf32로 바꾸고 뒤의 둘만 none으로 되돌린다(앞의 것은 남음)."""

            def fit(self, inputs, prediction_length, **options):  # type: ignore[no-untyped-def]
                torch.backends.fp32_precision = "tf32"
                torch.backends.cuda.matmul.fp32_precision = "tf32"
                torch.backends.cudnn.fp32_precision = "tf32"
                return super().fit(inputs, prediction_length, **options)

        days, closes = trending(400)
        forecaster = ChronosLoraForecaster(
            Changing(), starts=(300,), days=days, grid=settings_grid(("index",), (10,), (1e-4,)),
            validation_days=50,
        )
        forecaster.forecast_many([closes[:301]], (1,))
        assert forecaster.fits == 2
        assert torch.backends.fp32_precision == "none"
        assert torch.backends.cuda.matmul.fp32_precision == "none"
        assert torch.backends.cudnn.fp32_precision == "none"

    def test_restored_after_an_error_and_without_the_settings(self) -> None:
        from roboframework.models.index_finetune import kept_precision

        torch = self._torch()
        torch.backends.cudnn.fp32_precision = "ieee"
        with pytest.raises(RuntimeError):
            with kept_precision(torch):
                torch.backends.fp32_precision = "tf32"
                torch.backends.cudnn.fp32_precision = "tf32"
                raise RuntimeError("training failed")
        assert torch.backends.fp32_precision == "none" and torch.backends.cudnn.fp32_precision == "ieee"
        # 옛 torch(속성 없음)나 torch가 없을 때도 돈다.
        old = types.SimpleNamespace(backends=types.SimpleNamespace(cuda=types.SimpleNamespace()))
        with kept_precision(old):
            pass
        with kept_precision(None):
            pass


class TestTrainingData:
    """학습 자료는 a_f − gap까지이고 종목도 그날에서 잘린다. 미래를 바꿔도 예측이 그대로다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def test_training_stops_gap_days_before_each_fold(self) -> None:
        days, closes = trending(700)
        calls: list[dict[str, Any]] = []
        forecaster = ChronosLoraForecaster(
            FakePipeline(calls=calls),
            starts=fold_starts(list(range(300, 700)), 100),
            days=days,
            stocks=stocks_for(days),
            grid=settings_grid(("index", "stocks"), (10,), (1e-4,)),
            validation_days=50,
        )
        histories = [closes[: index + 1] for index in (300, 450, 699)]
        forecaster.forecast_many(histories, (1,))
        for call in calls:
            assert call["prediction_length"] == 20 and call["finetune_mode"] == "lora"
            assert call["seed"] == 0 and call["data_seed"] == 0
        # 구간 0의 학습 끝은 자리 280(300 − 20), 검증 학습 끝은 280 − 20 − 50 + 1 − 20 = 191.
        lengths = sorted({len(call["series"][0]) for call in calls})
        assert lengths == [192, 281, 292, 381, 492, 581]
        for call in calls:
            end = len(call["series"][0]) - 1
            assert call["series"][0] == pytest.approx([math.log(v) for v in closes[: end + 1]])
            # 종목은 그 날짜까지 자르고, 짧은 종목은 뺀다.
            assert all(len(series) == end + 1 for series in call["series"][1:])
            assert len(call["series"]) in (1, 3)

    def test_training_data_starts_at_the_given_day(self) -> None:
        days, closes = trending(700)
        calls: list[dict[str, Any]] = []
        forecaster = ChronosLoraForecaster(
            FakePipeline(calls=calls),
            starts=fold_starts(list(range(300, 700)), 100),
            days=days,
            stocks=stocks_for(days),
            grid=settings_grid(("index", "stocks"), (10,), (1e-4,)),
            validation_days=50,
            train_start=days[100],
        )
        forecaster.forecast_many([closes[: index + 1] for index in (300, 450)], (1,))
        # 지수와 종목 모두 시작일 앞의 날은 학습에 넣지 않는다. 끝은 그대로 a_f − gap이다.
        assert sorted({len(call["series"][0]) for call in calls}) == [92, 181, 192, 281]
        for call in calls:
            assert call["series"][0][0] == pytest.approx(math.log(closes[100]))
            assert all(len(series) == len(call["series"][0]) for series in call["series"][1:])
        report = forecaster.report()
        assert report["train_start"] == days[100].isoformat() and report["train_first_day"] == days[100].isoformat()
        # 시작일 뒤의 자료가 검증 학습에 모자라면 그 구간은 원래 모델이다.
        late = ChronosLoraForecaster(
            FakePipeline(), starts=(300,), days=days, grid=settings_grid(("index",), (10,), (1e-4,)),
            validation_days=50, train_start=days[200],
        )
        late.forecast_many([closes[:301]], (1,))
        (fold,) = late.report()["folds"]
        assert fold["chosen"] == "base" and "too short" in fold["note"] and late.fits == 0
        with pytest.raises(ValueError, match="days"):
            ChronosLoraForecaster(FakePipeline(), starts=(300,), grid=settings_grid(("index",), (10,), (1e-4,)),
                                  train_start=days[0])

    def test_changing_the_future_changes_nothing_before(self) -> None:
        days, closes = trending(700)
        changed = closes[:520] + [value * 2 for value in closes[520:]]
        results = []
        for series in (closes, changed):
            forecaster = ChronosLoraForecaster(
                FakePipeline(),
                starts=fold_starts(list(range(300, 700)), 100),
                days=days,
                grid=settings_grid(("index",), (10,), (1e-4,)),
                validation_days=50,
            )
            results.append(forecaster.forecast_many([series[: index + 1] for index in range(300, 521, 20)]))
        assert results[0] == results[1]

    def test_peeking_check_passes(self) -> None:
        days, closes = trending(500)
        forecaster = ChronosLoraForecaster(
            FakePipeline(),
            starts=fold_starts(list(range(300, 500)), 100),
            days=days,
            grid=settings_grid(("index",), (10,), (1e-4,)),
            validation_days=50,
        )
        assert check_no_peeking(forecaster, closes, list(range(300, 500)))


class TestChoosing:
    """고르기는 학습 자료 안의 검증만 쓰고, 고른 횟수를 센다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def test_better_setting_is_chosen_and_counted(self) -> None:
        days, closes = trending(600)
        forecaster = ChronosLoraForecaster(
            FakePipeline(),
            starts=fold_starts(list(range(300, 600)), 100),
            days=days,
            stocks=stocks_for(days),
            validation_days=50,
        )
        forecaster.forecast_many([closes[: index + 1] for index in (300, 400, 599)], (1, 5))
        report = forecaster.report()
        assert report["selection_trials"] == 3 * 9
        assert [fold["chosen"] for fold in report["folds"]] == ["index/steps=200/lr=0.0001"] * 3
        first = report["folds"][0]
        assert first["train_end"] == 280 and first["train_end_day"] == days[280].isoformat()
        scores = {item["setting"]: item["score"] for item in first["scores"]}
        # 원래 모델은 늘 0%와 같아 1이다.
        assert scores["base"] == pytest.approx(1.0)
        assert scores["index/steps=200/lr=0.0001"] < scores["index/steps=200/lr=1e-05"] < 1
        # 9개 후보의 검증 학습 + 구간마다의 마지막 학습. 원래 모델은 학습하지 않는다.
        assert report["fits"] == 3 * 8 + 3

    def test_ties_keep_the_base_model(self) -> None:
        days, closes = trending(400)
        grid = settings_grid(("index",), (10, 20), (1e-4,))
        forecaster = ChronosForecaster("x", FakePipeline(learn=False))
        chosen, scores, note = choose_setting(
            lambda end, setting: forecaster, closes, grid, gap=20, validation_days=50
        )
        assert chosen == grid[0] and len(scores) == 3 and note == ""

    def test_short_history_uses_the_base_model(self) -> None:
        grid = settings_grid(("index",), (10,), (1e-4,))
        chosen, scores, note = choose_setting(lambda end, setting: None, [1.0] * 60, grid, gap=20, validation_days=50)
        assert chosen == grid[0] and scores == () and "too short" in note


class TestRefusals:
    """peft가 없으면 멈추고, 종목 없이 종목 후보를 쓰면 거부한다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def test_peft_missing(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "peft", None)
        days, closes = trending(400)
        forecaster = ChronosLoraForecaster(
            FakePipeline(), starts=(300,), days=days, grid=settings_grid(("index",), (10,), (1e-4,)),
            validation_days=50,
        )
        with pytest.raises(MissingPackageError, match="peft"):
            forecaster.forecast_many([closes[:301]], (1,))

    def test_stocks_needed(self) -> None:
        with pytest.raises(ValueError, match="stocks"):
            ChronosLoraForecaster(FakePipeline(), starts=(300,), grid=settings_grid(("stocks",), (10,), (1e-4,)))
        with pytest.raises(ValueError):
            ChronosLoraForecaster(FakePipeline(), starts=())


class TestRegimes:
    """잔잔한 때와 출렁인 때: 그날까지의 종가만으로 나누고, 재는 틀의 예측으로 성적을 낸다.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def test_labels_by_hand(self) -> None:
        # 수익률의 크기가 앞 300일은 0.5%, 그 뒤는 2%다. 큰 쪽으로 바뀐 뒤의 날은 출렁인 때다.
        values = [100.0]
        for index in range(400):
            step = 0.005 if index < 300 else 0.02
            values.append(values[-1] * math.exp(step if index % 2 else -step))
        labels = regime_labels(values, [100, 271, 272, 299, 330, 399], window=20, lookback=252)
        assert labels[:2] == ["unknown", "unknown"]
        # 272일: 수익률이 늘 ±0.5%라 변동성이 앞의 중앙값과 같다(크지 않음) → 잔잔한 때.
        assert labels[2] == "calm" and labels[3] == "calm"
        assert labels[4] == "volatile" and labels[5] == "volatile"
        # 그날 뒤의 종가를 바꿔도 그날의 때는 그대로다.
        changed = values[:331] + [value * 3 for value in values[331:]]
        assert regime_labels(changed, [330]) == regime_labels(values, [330])

    def test_scores_use_the_recorded_forecasts(self) -> None:
        days, closes = trending(400)
        recorders = [RecordingForecaster(item) for item in baselines()]
        evaluation = evaluate_forecasters(days, closes, recorders, end=days[-1], skip=300)
        chosen = list(range(300, 400))
        regimes = regime_scores(recorders, closes, chosen)
        labels = regime_labels(closes, chosen)
        assert regimes["days"]["calm"] + regimes["days"]["volatile"] == 100 and regimes["days"]["unknown"] == 0
        assert regimes["days"]["calm"] == labels.count("calm")
        # 잔잔한 때의 1일 RMSE를 직접 계산한 값과 견준다.
        rows = [index for index, label in zip(chosen, labels) if label == "calm" and index + 1 < len(closes)]
        recent = recorders[1]
        forecasts = [recent.seen[(index + 1, closes[index])][1] for index in rows]
        actuals = [math.log(closes[index + 1] / closes[index]) for index in rows]
        refs = {item.name: [item.seen[(index + 1, closes[index])][1] for index in rows] for item in recorders}
        want = score_horizon("recent_mean_5", 1, forecasts, actuals, refs)
        got = regimes["models"]["recent_mean_5"]["calm"][0]
        assert got["count"] == want.count and got["rmse"] == pytest.approx(want.rmse)
        assert "passes" not in got and "holm_p" not in got
        assert evaluation.days[0] == days[300]
        with pytest.raises(ValueError, match="baselines"):
            regime_scores(recorders[:1], closes, chosen)


def _parquet(path: Path, columns: dict[str, Any]) -> Path:
    pq.write_table(pa.table(columns), path)
    return path


class TestCommand:
    """명령의 JSON과 홀드아웃 거부.

    @doc: knowledge/semantic/design/Models.md#165-chronos-2의-추가학습
    """

    def test_json(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        days, closes = trending(420)
        path = _parquet(tmp_path / "c.parquet", {"day": pa.array(days, pa.date32()), "close": closes})
        stocks = _parquet(
            tmp_path / "s.parquet",
            {"day": pa.array(days, pa.date32()), "symbol": ["A"] * len(days), "close": [10.0 + i for i in range(420)]},
        )
        assert read_stocks(stocks)["A"][0] == (days[0], 10.0)
        monkeypatch.setattr(
            index_foundation, "build", lambda name, **options: ChronosForecaster("chronos-2", FakePipeline())
        )
        output = tmp_path / "out.json"
        arguments = [
            "--closes", str(path), "--end", "2025-05-22", "--models-dir", str(tmp_path), "--work-dir",
            str(tmp_path / "work"), "--stocks", str(stocks), "--skip", "300", "--fold-days", "60",
            "--validation-days", "30", "--steps", "10", "--learning-rates", "1e-4", "--output", str(output),
            "--train-start", days[10].isoformat(),
        ]
        assert main(arguments) == 0
        assert "selection_trials=" in capsys.readouterr().out
        document = json.loads(output.read_text())
        assert [item["model"] for item in document["models"]][-2:] == ["chronos-2", "chronos-2-lora"]
        assert document["comparisons"] == 6
        assert document["finetune"]["grid"] == ["base", "index/steps=10/lr=0.0001", "stocks/steps=10/lr=0.0001"]
        assert document["finetune"]["selection_trials"] == 3 * len(document["finetune"]["folds"])
        assert document["peeking_checked"]["chronos-2-lora"]
        assert document["finetune"]["train_start"] == days[10].isoformat()
        finetune = document["finetune"]
        assert finetune["seed"] == 0 and finetune["fold_days"] == 60 and finetune["train_batch"] == 256
        assert finetune["inputs"]["closes"] == {"name": "c.parquet", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        assert finetune["inputs"]["stocks"]["name"] == "s.parquet"
        # 때마다의 성적: 견줄 대상 셋, 원래 모델, 추가학습한 모델이 같은 날로 나뉜다.
        regimes = document["regimes"]
        assert set(regimes["models"]) == {"zero", "recent_mean_5", "history_mean", "chronos-2", "chronos-2-lora"}
        assert sum(regimes["days"].values()) == 120 and regimes["window"] == 20 and regimes["lookback"] == 252

    def test_refusals(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
        days, closes = trending(420)
        path = _parquet(tmp_path / "c.parquet", {"day": pa.array(days, pa.date32()), "close": closes})
        base = ["--closes", str(path), "--models-dir", str(tmp_path), "--work-dir", str(tmp_path)]
        assert main([*base, "--end", "2025-05-23"]) == 2
        assert "holdout" in capsys.readouterr().err
        monkeypatch.setitem(sys.modules, "peft", None)
        assert main([*base, "--end", "2025-05-01"]) == 2
        assert "peft" in capsys.readouterr().err
