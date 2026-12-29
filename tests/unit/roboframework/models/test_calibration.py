"""예측의 크기 맞추기 테스트. 값은 손으로 계산했다.

@doc: knowledge/semantic/design/Models.md#14-예측의-크기-맞추기
"""

import hashlib
import importlib
import json
import math
import random
from collections.abc import Sequence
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
    PartKind,
    TrainingExamples,
    find_part,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Calibration,
    CalibrationError,
    Experiment,
    ExperimentError,
    ExperimentModel,
    MarketShare,
    ModelFileError,
    Observation,
    RankLinear,
    StockShare,
    TopEqualWeightPolicy,
    compare_errors,
    compute_experiment_features,
    experiment_from_json,
    experiment_to_json,
    load_experiment_model,
    measure_slope,
    save_experiment_model,
    train_experiment,
)
from roboframework.models.calibration import check_slope, fit_market_share, fit_stock_share
from roboframework.models.experiment_model import _predict_unlearned_days

type Document = dict[str, Any]

# 예측 -1, 0, 1의 두 쪽에서 평균을 뺀 것.
LOW_SIDE = (-2 / 3, 1 / 3, 1 / 3)
HIGH_SIDE = (-1 / 3, -1 / 3, 2 / 3)


def _share(low: float, high: float, errors: Sequence[float] = (0.01,)) -> StockShare:
    return StockShare(
        low_scale=low,
        high_scale=high,
        scale_t=3.0,
        bend_t=0.0,
        measured_slope=1.0,
        block_count=20,
        rank_errors=tuple(errors),
    )


def _market(average: float, kept: float, error: float = 0.0) -> MarketShare:
    return MarketShare(
        average=average, kept_share=kept, error=error, variance=0.0, sample_count=24.0
    )


class TestMarketShare:
    """fit_market_share: 증거만큼만 남긴다.

    @doc: knowledge/semantic/design/Models.md#141-시장의-몫
    """

    @pytest.mark.parametrize("sign", [1, -1])
    def test_by_hand(self, sign: int) -> None:
        share = fit_market_share([sign * value for value in (0.03, 0.01, 0.05, -0.01)], 1)
        # 평균 0.02, 분산 0.0005, 표본 4. t² = 0.0004 × 3 ÷ 0.0005 = 2.4.
        assert share.average == pytest.approx(sign * 0.02)
        assert share.variance == pytest.approx(0.0005)
        assert share.error == pytest.approx(math.sqrt(0.0005 / 3))
        assert share.kept_share == pytest.approx(1 - 1 / 2.4)
        assert share.premium == pytest.approx(sign * 0.02 * (1 - 1 / 2.4))

    def test_overlapping_days_are_not_counted_as_evidence(self) -> None:
        values = [0.03, 0.01, 0.05, -0.01] * 2
        # 예측 기간이 2일이면 8일의 표본은 넷이다.
        assert fit_market_share(values, 2).kept_share == pytest.approx(1 - 1 / 2.4)
        assert fit_market_share(values, 1).kept_share > 1 - 1 / 2.4

    @pytest.mark.parametrize(
        ("values", "horizon"), [((0.05, -0.04, 0.03, -0.03), 1), ((0.0, 0.0), 1), ((0.01, 0.02), 2)]
    )
    def test_no_evidence_means_no_premium(self, values: tuple[float, ...], horizon: int) -> None:
        assert fit_market_share(values, horizon).premium == 0

    def test_needs_a_day(self) -> None:
        with pytest.raises(ValueError, match="at least one day"):
            fit_market_share([], 1)


class TestStockShare:
    """fit_stock_share: 배율, 오차, 계산을 의심하는 확인.

    @doc: knowledge/semantic/design/Models.md#142-종목의-몫
    """

    def test_one_scale_by_hand(self) -> None:
        slopes = (0.5, 0.7, 0.5, 0.7)
        share = fit_stock_share([(-1, 1)] * 4, [(9 - s, 9 + s) for s in slopes], 1)
        # 종목이 둘이면 두 쪽을 나눌 수 없다. 기울기 0.6, 오차² = 4 × 0.2² × (4/3) ÷ 8² = 1/300.
        assert share.bend_t == 0
        assert share.scale_t == pytest.approx(0.6 * math.sqrt(300))
        assert share.low_scale == share.high_scale == pytest.approx(0.6 * (1 - 1 / 108))
        assert share.block_count == 4

    def test_two_scales_and_errors_by_hand(self) -> None:
        lows = (1.0, 1.2, 0.8, 1.0)
        returns = [
            [low * a + 0.2 * b for a, b in zip(LOW_SIDE, HIGH_SIDE, strict=True)] for low in lows
        ]
        share = fit_stock_share([(-1, 0, 1)] * 4, returns, 1)
        # 배율 하나: 0.6, 오차² 1/600. 두 쪽: 1과 0.2, 차이의 오차² 1/150.
        assert share.scale_t == pytest.approx(0.6 * math.sqrt(600))
        assert share.bend_t == pytest.approx(-0.8 * math.sqrt(150))
        kept, bent = 1 - 1 / 216, 1 - 1 / 96
        assert share.low_scale == pytest.approx((0.6 + bent * 0.4) * kept)
        assert share.high_scale == pytest.approx((0.6 - bent * 0.4) * kept)
        # 남은 오차는 낮은 쪽의 배율이 날마다 다른 몫이다. 그 표준편차를 √4로 나눈다.
        spread = math.sqrt(0.08 / 3) / 2
        assert share.rank_errors == pytest.approx([spread * abs(side) for side in LOW_SIDE])
        assert 1 <= share.measured_slope < 1.01

    @pytest.mark.parametrize("flip", [(0.5, -0.6, 0.4, -0.3), (-0.5, -0.6, -0.4, -0.5)])
    def test_no_evidence_or_wrong_direction_means_zero(self, flip: tuple[float, ...]) -> None:
        share = fit_stock_share([(-1, 0, 1)] * 4, [(-s, 0, s) for s in flip], 1)
        assert share.low_scale == share.high_scale == 0
        assert share.measured_slope == 0

    def _two_sided(self, low: float, high: float) -> list[list[float]]:
        """예측 -1, 0, 1의 낮은 쪽과 높은 쪽의 기울기가 거의 일정한 나흘의 실제."""
        return [
            [(low + change) * a + high * b for a, b in zip(LOW_SIDE, HIGH_SIDE, strict=True)]
            for change in (0.0, 0.02, -0.02, 0.0)
        ]

    def test_opposite_predictions_are_not_used_even_on_one_side(self) -> None:
        # 높은 쪽만 맞고 전체로는 뚜렷이 반대다.
        share = fit_stock_share([(-1, 0, 1)] * 4, self._two_sided(-1.0, 0.3), 1)
        assert share.scale_t < -10
        assert (share.low_scale, share.high_scale) == (0, 0)

    def test_one_side_cut_to_zero_is_not_suspected(self) -> None:
        share = fit_stock_share([(-1, 0, 1)] * 4, self._two_sided(-0.5, 1.0), 1)
        assert share.scale_t > 10
        assert share.low_scale == 0
        assert share.high_scale == pytest.approx(1, abs=0.01)
        # 잘린 쪽 때문에 기울기가 기준보다 작다. 확인을 건너뛰지 않으면 학습이 멈춘다.
        assert share.measured_slope < 0.8

    def test_doubled_calculation_stops_the_training(self, monkeypatch: pytest.MonkeyPatch) -> None:
        sums = importlib.import_module("roboframework.models.calibration")._SideSums
        fit = sums.fit

        def doubled(self: Any) -> Any:
            (low, high), *others = fit(self)
            return (2 * low, 2 * high), *others

        days, returns = [(-1, 0, 1)] * 4, self._two_sided(1.0, 0.6)
        assert fit_stock_share(days, returns, 1).measured_slope == pytest.approx(1, abs=0.01)
        monkeypatch.setattr(sums, "fit", doubled)
        with pytest.raises(CalibrationError, match="slope of 0.50"):
            fit_stock_share(days, returns, 1)

    def test_predictions_without_a_difference(self) -> None:
        share = fit_stock_share([(0.1, 0.1)] * 4, [(-1, 1)] * 4, 1)
        assert (share.low_scale, share.high_scale, share.scale_t) == (0, 0, 0)

    def test_doubled_scales_are_suspected(self) -> None:
        days = [(-1.0, 0.0, 1.0)] * 4
        returns = [(-s, 0.0, s) for s in (0.5, 0.7, 0.5, 0.7)]
        share = fit_stock_share(days, returns, 1)
        table = [
            {date(2024, 1, number + 1): dict(enumerate(day)) for number, day in enumerate(values)}
            for values in (returns, [[2 * v for v in share.apply(day)] for day in days])
        ]
        slope = measure_slope(table[1], table[0])  # type: ignore[arg-type]
        assert slope == pytest.approx(share.measured_slope / 2)
        with pytest.raises(CalibrationError, match="slope of 0.50"):
            check_slope(slope, share.scale_t)
        # 증거가 뚜렷하지 않으면 의심하지 않는다.
        check_slope(slope, 1.9)
        check_slope(None, 9.0)

    def test_needs_enough_days(self) -> None:
        with pytest.raises(ValueError, match="at least two horizons"):
            fit_stock_share([(0, 1)] * 3, [(0, 1)] * 3, 2)


class TestCalibration:
    """Calibration: 하루의 예측을 고친다.

    @doc: knowledge/semantic/design/Models.md#142-종목의-몫
    """

    def test_apply_by_hand(self) -> None:
        calibration = Calibration(market=_market(0.02, 0.5), stock=_share(0.5, 0.2))
        # 평균 0.04를 빼면 -0.02, -0.01, 0.03이고, 배율을 곱하면 -0.01, -0.005, 0.006이다.
        values = calibration.apply([0.02, 0.03, 0.07])
        assert values == pytest.approx([0.003, 0.008, 0.019], abs=2e-9)
        assert sum(values) / 3 == pytest.approx(0.01, abs=2e-9)

    @pytest.mark.parametrize(("low", "high"), [(1.0, 0.0), (0.0, 1.0), (0.0, 0.0), (0.3, 2.0)])
    def test_order_is_kept_even_among_equal_values(self, low: float, high: float) -> None:
        rng = random.Random(2)
        returns = [rng.gauss(0.01, 0.02) for _ in range(50)]
        values = Calibration(market=_market(0.0, 0.0), stock=_share(low, high)).apply(returns)
        by_value = sorted(range(50), key=values.__getitem__)
        assert by_value == sorted(range(50), key=returns.__getitem__)

    def test_zero_does_not_become_a_reason_to_buy(self) -> None:
        values = Calibration(market=_market(0.03, 0.0), stock=_share(0, 0)).apply([0.1, 0.2, 0.3])
        assert max(values) == 0
        assert all(-1.1e-9 < value <= 0 for value in values)

    def test_standard_errors(self) -> None:
        calibration = Calibration(
            market=_market(0.02, 0.5, error=0.03), stock=_share(1, 1, (0.04, 0.0))
        )
        assert calibration.standard_errors([5, 1, 3, 9]) == pytest.approx([0.03, 0.05, 0.05, 0.03])

    def test_document_round_trip_and_wrong_values(self) -> None:
        calibration = Calibration(market=_market(0.02, 0.5), stock=_share(0.5, 0.2, (0.1, 0.2)))
        document = json.loads(json.dumps(calibration.to_document()))
        assert Calibration.from_document(document) == calibration
        for part, name, value in [
            ("market", "average", "0.02"),
            ("market", "other", 1.0),
            ("stock", "low_scale", -0.1),
            ("stock", "high_scale", None),
            ("stock", "rank_errors", []),
            ("stock", "rank_errors", "0.1"),
        ]:
            changed = json.loads(json.dumps(document))
            changed[part][name] = value
            with pytest.raises((TypeError, ValueError)):
                Calibration.from_document(changed)
        with pytest.raises(ValueError):
            Calibration.from_document({"market": document["market"]})


class TestComparison:
    """compare_errors, measure_slope: 켠 것과 끈 것을 견준다.

    @doc: knowledge/semantic/design/Models.md#145-어디에-두고-어떻게-켜나
    """

    def _tables(self, scales: Sequence[float], stocks: list[Instrument]) -> dict[date, Any]:
        return {
            date(2024, 1, 1) + timedelta(days=number): dict(
                zip(stocks, (7 - scale, 7 + scale), strict=True)
            )
            for number, scale in enumerate(scales)
        }

    def test_by_hand(self, kr_stock: Instrument, kr_etf: Instrument) -> None:
        stocks = [kr_stock, kr_etf]
        returns = self._tables((1, 1, 1), stocks)
        calibrated = self._tables((1, 2, 1), stocks)
        plain = self._tables((3, 3, 1), stocks)
        # 제곱 오차는 (0, 1, 0)과 (4, 4, 0), 차이는 -4, -3, 0이다. 하루의 평균은 빠진다.
        expected = (-7 / 3) / (math.sqrt((25 / 9 + 4 / 9 + 49 / 9) / 2) / math.sqrt(3))
        assert compare_errors(calibrated, plain, returns, horizon_days=1) == pytest.approx(expected)
        assert compare_errors(plain, calibrated, returns, horizon_days=1) == pytest.approx(-expected)
        assert compare_errors(plain, plain, returns, horizon_days=1) == 0
        # 기울기 = (1 + 2 + 1) ÷ (1 + 4 + 1).
        assert measure_slope(calibrated, returns) == pytest.approx(4 / 6)
        assert measure_slope(self._tables((0, 0), stocks), returns) is None

    def test_rejects_other_days_and_stocks(self, kr_stock: Instrument, kr_etf: Instrument) -> None:
        stocks = [kr_stock, kr_etf]
        three, two = self._tables((1, 1, 1), stocks), self._tables((1, 1), stocks)
        with pytest.raises(ValueError, match="same days"):
            compare_errors(three, two, three, horizon_days=1)
        with pytest.raises(ValueError, match="at least 4 days"):
            compare_errors(three, three, three, horizon_days=2)
        with pytest.raises(ValueError, match="same instruments"):
            measure_slope(three, two)


# 실험으로서의 크기 맞추기

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(300)]
RATES = {day: Decimal("3.5") for day in DAYS}
PERIOD = {"start": DAYS[146], "end": DAYS[249], "version": "1.0.0"}


def _series(changed_after: int | None = None) -> dict[Instrument, DailySeries]:
    rng = random.Random(5)
    series = {}
    for number in range(20):
        price, closes = 100_000.0, []
        for position in range(len(DAYS)):
            price *= 1 + rng.gauss(0.001, 0.005 + number / 1_000)
            later = changed_after is not None and position > changed_after
            closes.append(Decimal(round(price * (1 + later * number))))
        stock = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        series[stock] = DailySeries(
            days=DAYS,
            closes=closes,
            volumes=[Decimal(rng.randrange(100, 9_000)) for _ in DAYS],
            share_factors=[Fraction(1)] * len(DAYS),
        )
    return series


TREES = {
    "depth": 2, "feature_share": 1.0, "l2": 1.0, "learning_rate": 0.1,
    "max_trees": 50, "min_rows_per_leaf": 50, "row_share": 0.7,
}


@pytest.fixture
def document(experiment_document: Document) -> Document:
    """예측 기간 5일에 크기를 맞추는 실험.

    @doc: knowledge/semantic/design/Models.md#145-어디에-두고-어떻게-켜나
    """
    experiment_document["target"]["params"]["horizon_days"] = 5
    experiment_document["calibration"] = {"name": "evidence"}
    return experiment_document


def _load(document: Document) -> Experiment:
    return experiment_from_json(json.dumps(document))


def _rows(model: ExperimentModel, day: date, rate: str = "3.5") -> Observation:
    rates = {one: Decimal(rate) for one in DAYS}
    rows = compute_experiment_features(model.experiment, DAYS, _series(), [day], rates=rates)
    as_of = datetime.combine(day, time(20, 30), tzinfo=Market.KR.timezone)
    return Observation(as_of=as_of, features=rows[day])


class TestExperiment:
    """실험 파일의 calibration.

    @doc: knowledge/semantic/design/Models.md#145-어디에-두고-어떻게-켜나
    """

    def test_plain_experiments_keep_their_id(self, document: Document) -> None:
        calibrated = _load(document)
        del document["calibration"]
        plain = _load(document)
        assert "calibration" not in experiment_to_json(plain)
        without_seed = {key: value for key, value in document.items() if key != "seed"}
        # 이 항목이 생기기 전의 계산을 그대로 적은 것이다.
        text = json.dumps(
            {"experiment": without_seed, "parts": plain.part_revisions},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        assert plain.id == hashlib.sha256(text.encode()).hexdigest()
        assert calibrated.id != plain.id
        assert {"kind": "calibration", "name": "evidence", "revision": 1} in calibrated.part_revisions
        assert _load(json.loads(experiment_to_json(calibrated))) == calibrated

    @pytest.mark.parametrize(
        ("changes", "message"),
        [
            ({"calibration": None}, "calibration must be a JSON object"),
            ({"calibration": {"name": "none"}}, "must be 'evidence'"),
            ({"calibration": {"name": "evidence", "strength": 1}}, "must have keys"),
            ({"periods": {"training_days": 44, "validation_days": 30}}, "at least 45, got 44"),
            (
                {
                    "target": {"name": "forward_excess_return", "params": {"horizon_days": 5}},
                    "architecture": {"name": "rank_linear", "params": {}},
                },
                "can be traded",
            ),
        ],
    )
    def test_rejects(self, document: Document, changes: Document, message: str) -> None:
        with pytest.raises(ExperimentError, match=message):
            _load(document | changes)

    def test_rejects_market_trend(self, document: Document) -> None:
        document["architecture"]["params"]["uses_market_trend"] = True
        document["features"].append({"name": "universe_return", "params": {"days": 126}})
        with pytest.raises(ExperimentError, match="whole universe"):
            _load(document)

    def test_trees_take_market_features(self, document: Document) -> None:
        """시장 지표를 종목 사이의 차이에만 쓰는 구조는 크기 맞추기와 함께 쓸 수 있다(I62)."""
        document["architecture"] = {"name": "boosted_trees", "params": TREES}
        before = _load(document)
        document["features"].append({"name": "universe_return", "params": {"days": 126}})
        experiment = _load(document)
        assert experiment.calibration == "evidence"
        assert "universe_return_126d" in [column.name for column in experiment.columns]
        assert experiment.id != before.id


class TestTraining:
    """크기를 맞추는 실험의 학습, 예측, 저장.

    @doc: knowledge/semantic/design/Models.md#146-계산의-순서와-저장
    """

    def _train(self, document: Document, **changes: Any) -> ExperimentModel:
        values = {"series": _series(), "rates": RATES} | PERIOD | changes
        return train_experiment(_load(document), DAYS, values.pop("series"), **values)

    def test_prediction_is_the_calibrated_stock_part(self, document: Document) -> None:
        model = self._train(document)
        assert model.calibration is not None
        assert model.calibration.market.sample_count == 99 / 5
        observation = _rows(model, DAYS[255])
        forecast = model.predict(observation)
        assert forecast.prediction_name == "forward_risk_premium_5d"
        values = [prediction.value for prediction in forecast.predictions.values()]
        assert sum(values) / len(values) == pytest.approx(
            model.calibration.market.premium, abs=1e-8
        )
        # 무위험 수익률은 시장의 몫에서 이미 뺐으므로 그날의 금리가 달라도 같다.
        assert model.predict(_rows(model, DAYS[255], rate="9.9")) == forecast
        assert TopEqualWeightPolicy(horizon_days=5).decide(observation, forecast)

    @pytest.mark.xgboost_process
    def test_trees_with_market_features(self, document: Document) -> None:
        """시장 지표는 종목의 몫에만 쓰이고 시장의 몫은 보정이 정한다(I62)."""
        pytest.importorskip("xgboost")
        document["architecture"] = {"name": "boosted_trees", "params": TREES}
        document["features"].append({"name": "universe_return", "params": {"days": 126}})
        model = self._train(document)
        assert model.calibration is not None
        values = [p.value for p in model.predict(_rows(model, DAYS[255])).predictions.values()]
        assert sum(values) / len(values) == pytest.approx(model.calibration.market.premium, abs=1e-9)

    def test_market_share_uses_the_rates_of_the_training_days(self, document: Document) -> None:
        low, high = (
            self._train(document, rates={day: Decimal(rate) for day in DAYS})
            for rate in ("0", "36.5")
        )
        assert low.calibration is not None
        assert high.calibration is not None
        # 연 36.5%는 달력으로 7일에 0.7%다.
        assert low.calibration.market.average - high.calibration.market.average == pytest.approx(
            0.007
        )
        assert low.calibration.stock == high.calibration.stock
        with pytest.raises(ValueError, match="needs rates"):
            self._train(document, rates=None)

    def test_values_after_the_period_change_nothing(self, document: Document) -> None:
        model = self._train(document)
        rates = {day: rate if day <= PERIOD["end"] else Decimal(50) for day, rate in RATES.items()}
        other = self._train(document, series=_series(changed_after=249), rates=rates)
        assert other.calibration == model.calibration
        assert other.fitted.to_files() == model.fitted.to_files()

    def test_plain_experiment_is_untouched(self, document: Document) -> None:
        del document["calibration"]
        model = self._train(document)
        assert model.calibration is None
        assert model.fitted.to_files() == self._train(document, rates=None).fitted.to_files()

    def test_each_day_is_predicted_by_a_model_that_did_not_learn_it(
        self, document: Document
    ) -> None:
        rng = random.Random(1)
        columns = (Column("one", ColumnScope.STOCK),)
        days = [
            ExampleDay(
                features=FeatureDay(
                    columns=columns,
                    stock_rows=tuple(sorted((rng.random(),) for _ in range(6))),
                    universe_values=(),
                ),
                targets=tuple(rng.gauss(0, 1) for _ in range(6)),
            )
            for _ in range(40)
        ]
        target: Any = find_part(PartKind.TARGET, "forward_return")

        def predict(examples: list[ExampleDay]) -> list[Sequence[float]]:
            return _predict_unlearned_days(
                lambda chosen: RankLinear().fit(
                    TrainingExamples(columns=columns, horizon_days=5, days=tuple(chosen)), {}, 0
                ),
                examples,
                target,
                _load(document),
            )

        expected = predict(days)
        assert len(expected) == 40
        # 둘째 토막(10~19일)과 앞뒤 5일의 정답을 모두 바꿔도 그 토막의 예측은 같다.
        changed = [
            replace(day, targets=day.targets[::-1]) if 5 <= number < 25 else day
            for number, day in enumerate(days)
        ]
        assert predict(changed)[10:20] == expected[10:20]
        assert predict(changed)[:10] != expected[:10]
        with pytest.raises(ValueError, match="at least 40 training days with answers, got 39"):
            predict(days[:39])

    def test_save_and_load(self, document: Document, tmp_path: Path) -> None:
        model = self._train(document)
        folder = tmp_path / "model"
        save_experiment_model(model, folder)
        loaded = load_experiment_model(folder)
        assert loaded.calibration == model.calibration
        observation = _rows(model, DAYS[260])
        assert loaded.predict(observation) == model.predict(observation)

        def rewrite(changes: dict[str, bytes | None]) -> None:
            for name, content in changes.items():
                (folder / name).unlink(missing_ok=True)
                if content is not None:
                    (folder / name).write_bytes(content)
            record = json.loads((folder / "checksums.json").read_bytes())
            record["sha256"] = {
                path.relative_to(folder).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in sorted(folder.rglob("*.json"))
                if path.name != "checksums.json"
            }
            (folder / "checksums.json").write_text(json.dumps(record, indent=2) + "\n")

        content = (folder / "calibration.json").read_bytes()
        rewrite({"calibration.json": content.replace(b'"low_scale"', b'"lower_scale"')})
        with pytest.raises(ModelFileError, match="cannot load"):
            load_experiment_model(folder)
        rewrite({"calibration.json": None})
        with pytest.raises(ModelFileError, match="exactly when the experiment asks"):
            load_experiment_model(folder)
        del document["calibration"]
        save_experiment_model(self._train(document), tmp_path / "plain")
        assert not (tmp_path / "plain" / "calibration.json").exists()

    def test_calibration_must_match_the_experiment(self, document: Document) -> None:
        model = self._train(document)
        fields = {"experiment": model.experiment, "fitted": model.fitted, "manifest": model.manifest}
        with pytest.raises(ValueError, match="exactly when"):
            ExperimentModel(**fields)
        with pytest.raises(TypeError, match="must be Calibration"):
            ExperimentModel(**fields, calibration=1)  # type: ignore[arg-type]
