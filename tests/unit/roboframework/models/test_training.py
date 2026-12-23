"""학습과 순위 상관 측정 테스트.

@doc: knowledge/semantic/design/Models.md#103-학습
"""

import random
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from zoneinfo import ZoneInfo

import pytest

from roboframework.features import FEATURE_NAMES, DailySeries, compute_features
from roboframework.market import AssetClass, BarInterval, Instrument, Market
from roboframework.models import (
    EvaluationSplit,
    ModelManifest,
    Observation,
    Prediction,
    PredictionModel,
    measure_rank_correlation,
    train_rank_linear_model,
)
from roboframework.models._ranks import rank_scores
from roboframework.models.training import fit_coefficients

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(260)]
TRUE_COEFFICIENTS = dict(zip(FEATURE_NAMES, (0.08, -0.03, -0.05, 0.02), strict=True))
Prices = dict[Instrument, list[Decimal]]


def _stock(number: int) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)


def _series(prices: Prices) -> dict[Instrument, DailySeries]:
    return {
        stock: DailySeries(
            days=DAYS[: len(closes)],
            closes=closes,
            volumes=[Decimal(1000 + 37 * int(stock.symbol) % 501)] * len(closes),
            share_factors=[Fraction(1)] * len(closes),
        )
        for stock, closes in prices.items()
    }


def _random_prices(count: int = 30, length: int = 260) -> Prices:
    generator = random.Random(7)
    prices: Prices = {}
    for number in range(count):
        price, closes = 10_000.0, []
        for _ in range(length):
            price *= 1 + generator.gauss(0, 0.02)
            closes.append(Decimal(round(price)))
        prices[_stock(number)] = closes
    return prices


def _true_values(rows: Mapping[Instrument, Mapping[str, float]]) -> dict[Instrument, float]:
    columns = [rank_scores([row[name] for row in rows.values()]) for name in FEATURE_NAMES]
    return {
        stock: sum(c * s for c, s in zip(TRUE_COEFFICIENTS.values(), scores, strict=True))
        for stock, scores in zip(rows, zip(*columns, strict=True), strict=True)
    }


class TestFitCoefficients:
    """fit_coefficients: 최소제곱 계수.

    @doc: knowledge/semantic/design/Models.md#103-학습
    """

    def _rows(self, seed: int) -> dict[Instrument, dict[str, float]]:
        generator = random.Random(seed)
        return {
            _stock(number): {
                name: generator.lognormvariate(0, 1) * 1000**index
                for index, name in enumerate(FEATURE_NAMES)
            }
            for number in range(200)
        }

    def test_recovers_exact_coefficients(self) -> None:
        features = {day: self._rows(index) for index, day in enumerate(DAYS[:5])}
        targets = {day: _true_values(rows) for day, rows in features.items()}
        assert fit_coefficients(features, targets) == pytest.approx(TRUE_COEFFICIENTS, abs=1e-12)

    def test_recovers_coefficients_from_noise(self) -> None:
        generator = random.Random(1)
        features = {day: self._rows(index) for index, day in enumerate(DAYS)}
        targets = {
            day: {s: v + generator.gauss(0, 0.1) for s, v in _true_values(rows).items()}
            for day, rows in features.items()
        }
        # 표준오차는 0.1 ÷ √(260 × 200 ÷ 12) ≈ 0.0015다.
        assert fit_coefficients(features, targets) == pytest.approx(TRUE_COEFFICIENTS, abs=0.006)

    def test_rejects_features_without_own_variation(self) -> None:
        rows = self._rows(0)
        first, second = FEATURE_NAMES[:2]
        targets = {DAYS[0]: _true_values(rows)}
        same = {s: {**row, second: row[first] * 2} for s, row in rows.items()}
        with pytest.raises(ValueError, match=second):
            fit_coefficients({DAYS[0]: same}, targets)
        flat = {s: {**row, first: 1.0} for s, row in rows.items()}
        with pytest.raises(ValueError, match=first):
            fit_coefficients({DAYS[0]: flat}, targets)


class TestTrain:
    """train_rank_linear_model: 시세에서 모델까지.

    @doc: knowledge/semantic/design/Models.md#103-학습
    """

    def test_recovers_coefficients_from_prices(self) -> None:
        # 150일의 통계량으로 정한 수익률을 정확히 20거래일 뒤인 170일 종가에 넣는다.
        prices = _random_prices()
        rows = compute_features(DAYS, _series(prices), [DAYS[150]])[DAYS[150]]
        for stock, value in _true_values(rows).items():
            prices[stock][170] = prices[stock][150] * (1 + Decimal(value))
        model = train_rank_linear_model(
            DAYS, _series(prices), start=DAYS[150], end=DAYS[170], version="1.0.0"
        )
        assert model.coefficients == pytest.approx(TRUE_COEFFICIENTS, abs=1e-12)
        metrics = model.manifest.evaluations[0].metrics
        assert metrics == {"mean_rank_correlation": pytest.approx(1), "day_count": 1}

    def test_values_after_end_change_nothing(self) -> None:
        prices = _random_prices()
        changed = {
            stock: closes[:201] + [Decimal(1 + int(stock.symbol))] * (int(stock.symbol) % 3 * 20)
            for stock, closes in prices.items()
        }
        train = {"start": DAYS[130], "end": DAYS[200], "version": "1.0.0"}
        model = train_rank_linear_model(DAYS, _series(prices), **train)
        other = train_rank_linear_model(DAYS, _series(changed), **train)
        assert other.coefficients == model.coefficients
        assert other.manifest == model.manifest
        # 마지막 날의 종가는 정답으로 쓴다.
        changed[_stock(0)][200] *= 2
        last = train_rank_linear_model(DAYS, _series(changed), **train)
        assert last.coefficients != model.coefficients

    def test_same_input_gives_same_coefficients(self) -> None:
        series = _series(_random_prices())
        shuffled = dict(reversed(series.items()))
        train = {"start": DAYS[0], "end": DAYS[200], "version": "1.0.0"}
        first = train_rank_linear_model(DAYS, series, **train).coefficients
        assert train_rank_linear_model(DAYS, series, **train).coefficients == first
        assert train_rank_linear_model(DAYS, shuffled, **train).coefficients == first

    def test_fills_manifest(self) -> None:
        model = train_rank_linear_model(
            DAYS, _series(_random_prices()), start=DAYS[0], end=DAYS[200], version="2.1.0"
        )
        manifest = model.manifest
        seoul = ZoneInfo("Asia/Seoul")
        assert (manifest.name, manifest.version) == ("momentum-kr", "2.1.0")
        assert manifest.features == FEATURE_NAMES
        assert manifest.prediction_name == "forward_excess_return_20d"
        assert (manifest.data[0].interval, manifest.data[0].lookback) == (BarInterval.DAY, 147)
        assert manifest.holding_period.minimum == timedelta(days=28)
        assert manifest.training_period is not None
        assert manifest.training_period.start == datetime(2024, 1, 1, tzinfo=seoul)
        assert manifest.training_period.end == datetime.combine(
            DAYS[201], datetime.min.time(), tzinfo=seoul
        )
        assert manifest.evaluations[0].split is EvaluationSplit.TRAINING
        # 이력이 차는 126일부터, 정답이 200일에 나오는 180일까지다.
        assert manifest.evaluations[0].metrics["day_count"] == 55

    def test_rejects_wrong_period(self) -> None:
        series = _series(_random_prices())

        def train(start: date, end: date) -> None:
            train_rank_linear_model(DAYS, series, start=start, end=end, version="1.0.0")

        with pytest.raises(ValueError, match="not a trading day"):
            train(DAYS[0], date(2030, 1, 1))
        with pytest.raises(ValueError, match="after end"):
            train(DAYS[200], DAYS[150])
        with pytest.raises(ValueError, match="both a universe and an answer"):
            train(DAYS[0], DAYS[145])
        with pytest.raises(ValueError, match="both a universe and an answer"):
            train(DAYS[150], DAYS[169])
        with pytest.raises(TypeError):
            train(datetime(2024, 1, 1), DAYS[200])
        with pytest.raises(ValueError, match="both a universe and an answer"):
            train_rank_linear_model(DAYS, {}, start=DAYS[0], end=DAYS[200], version="1.0.0")


class _FirstOnly(PredictionModel):
    """종목 하나만 예측하는 가짜 모델."""

    def __init__(self, manifest: ModelManifest) -> None:
        self._manifest = manifest

    @property
    def manifest(self) -> ModelManifest:
        return self._manifest

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        return {next(iter(observation.features)): Prediction(value=1, confidence=1)}


class _Recorder(PredictionModel):
    """받은 시각을 적어 두고 모든 종목에 같은 값을 주는 가짜 모델."""

    def __init__(self, manifest: ModelManifest) -> None:
        self._manifest = manifest
        self.seen: list[datetime] = []

    @property
    def manifest(self) -> ModelManifest:
        return self._manifest

    def _predict(self, observation: Observation) -> Mapping[Instrument, Prediction]:
        self.seen.append(observation.as_of)
        return dict.fromkeys(observation.features, Prediction(value=1, confidence=1))


class TestMeasureRankCorrelation:
    """measure_rank_correlation: 학습 기간과 검증 기간에 똑같이 쓴다.

    @doc: knowledge/semantic/design/Models.md#104-순위-상관
    """

    def test_training_and_validation_periods(self) -> None:
        prices = _random_prices()
        model = train_rank_linear_model(
            DAYS, _series(prices), start=DAYS[0], end=DAYS[180], version="1.0.0"
        )
        training = measure_rank_correlation(
            model, DAYS, _series(prices), start=DAYS[0], end=DAYS[180]
        )
        assert training.mean == model.manifest.evaluations[0].metrics["mean_rank_correlation"]
        period = {"start": DAYS[181], "end": DAYS[220]}
        validation = measure_rank_correlation(model, DAYS, _series(prices), **period)
        assert list(validation.daily) == DAYS[181:201]
        assert validation.undefined_days == ()
        assert validation.mean == pytest.approx(sum(validation.daily.values()) / 20)
        cut = {stock: closes[:221] for stock, closes in prices.items()}
        assert measure_rank_correlation(model, DAYS, _series(cut), **period) == validation

    def test_undefined_days_are_reported(self) -> None:
        prices = _random_prices()
        model = train_rank_linear_model(
            DAYS, _series(prices), start=DAYS[0], end=DAYS[180], version="1.0.0"
        )
        # 200일 뒤로 모두 거래가 끊겨 200일의 정답이 모두 0이다.
        cut = {stock: closes[:201] for stock, closes in prices.items()}
        result = measure_rank_correlation(
            model, DAYS, _series(cut), start=DAYS[200], end=DAYS[220]
        )
        assert result.undefined_days == (DAYS[200],)
        assert result.mean is None

    def test_observation_is_at_settled_time(
        self, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        model = _Recorder(make_manifest(features=(), prediction_name="forward_excess_return_20d"))
        measure_rank_correlation(
            model, DAYS, _series(_random_prices()), start=DAYS[130], end=DAYS[150]
        )
        assert model.seen == [datetime(2024, 5, 10, 20, 30, tzinfo=ZoneInfo("Asia/Seoul"))]

    def test_rejects_wrong_models(self, make_manifest: Callable[..., ModelManifest]) -> None:
        series = _series(_random_prices())
        period = {"start": DAYS[130], "end": DAYS[160]}
        with pytest.raises(ValueError, match="must predict forward_excess"):
            measure_rank_correlation(_FirstOnly(make_manifest()), DAYS, series, **period)
        partial = _FirstOnly(
            make_manifest(features=(), prediction_name="forward_excess_return_20d")
        )
        with pytest.raises(ValueError, match="whole universe"):
            measure_rank_correlation(partial, DAYS, series, **period)
        with pytest.raises(TypeError):
            measure_rank_correlation(None, DAYS, series, **period)  # type: ignore[arg-type]
