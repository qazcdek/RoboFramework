"""무위험 수익률을 넘는 몫의 예측과 학습 테스트.

@doc: knowledge/semantic/design/Models.md#107-riskpremiummodel
"""

import math
import random
from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import (
    FEATURE_NAMES,
    RISK_FREE_FEATURE,
    RISK_PREMIUM_NAME,
    UNIVERSE_RETURN_FEATURE,
    DailySeries,
    compute_features,
)
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    ModelError,
    ModelManifest,
    Observation,
    RiskPremiumModel,
    TargetWeights,
    TopEqualWeightPolicy,
    UniverseReturnFit,
    load_model,
    measure_rank_correlation,
    measure_universe_return_error,
    save_model,
    train_rank_linear_model,
    train_risk_premium_model,
)

DAYS = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(400)]
RATES = {day: Decimal("3.5") + Decimal(index % 7) / 100 for index, day in enumerate(DAYS)}
TRAINING: dict[str, Any] = {"start": DAYS[0], "end": DAYS[300], "version": "1.0.0"}
FIT = UniverseReturnFit(average_return=0.01, average_feature=0.1, slope=0.2)
Closes = dict[Instrument, list[Decimal]]


def _stock(number: int) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)


def _closes(drift: float) -> Closes:
    """날마다 평균 drift만큼 움직이는 30종목의 종가."""
    generator = random.Random(3)
    moves = [drift + generator.gauss(0, 0.004) for _ in DAYS]
    result: Closes = {}
    for number in range(30):
        price, closes = 1e6, []
        for move in moves:
            price *= 1 + move + generator.gauss(0, 0.005)
            closes.append(Decimal(round(price, 2)).quantize(Decimal("0.01")))
        result[_stock(number)] = closes
    return result


def _trending_closes() -> Closes:
    """시장이 긴 물결처럼 오르내려, 지난 6개월로 앞으로의 수익률을 짐작할 수 있는 종가."""
    result = _closes(0.0)
    for values in result.values():
        level = 1.0
        for index, value in enumerate(values):
            # 지난 126일의 가운데와 앞으로 20일의 가운데가 반 주기(73일) 떨어지게 한다.
            level *= 1.0 + 0.006 * math.cos(math.pi * index / 73)
            values[index] = (value * Decimal(level)).quantize(Decimal("0.01"))
    return result


def _series(closes: Closes) -> dict[Instrument, DailySeries]:
    return {
        stock: DailySeries(
            days=DAYS[: len(values)],
            closes=values,
            volumes=[Decimal(1000 + 37 * int(stock.symbol) % 501)] * len(values),
            share_factors=[Fraction(1)] * len(values),
        )
        for stock, values in closes.items()
    }


def _decide(
    model: RiskPremiumModel, closes: Closes, day: date, rates: Mapping[date, Decimal]
) -> TargetWeights:
    rows = compute_features(DAYS, _series(closes), [day], rates=rates)[day]
    as_of = datetime(day.year, day.month, day.day, 20, 30, tzinfo=Market.KR.timezone)
    observation = Observation(as_of=as_of, features=rows)
    return TopEqualWeightPolicy(count=5).decide(observation, model.predict(observation))


class TestRiskPremiumModel:
    """RiskPremiumModel: 평균의 예측 + 종목의 몫 - 무위험 수익률.

    @doc: knowledge/semantic/design/Models.md#107-riskpremiummodel
    """

    def _manifest(
        self, make_manifest: Callable[..., ModelManifest], **overrides: Any
    ) -> ModelManifest:
        fields = {
            "features": ("a", UNIVERSE_RETURN_FEATURE, RISK_FREE_FEATURE),
            "prediction_name": RISK_PREMIUM_NAME,
        }
        return make_manifest(**(fields | overrides))

    def test_matches_hand_calculation(
        self, as_of: datetime, make_manifest: Callable[..., ModelManifest]
    ) -> None:
        model = RiskPremiumModel(
            manifest=self._manifest(make_manifest), coefficients={"a": 0.04}, universe_return=FIT
        )
        shared = {UNIVERSE_RETURN_FEATURE: -0.05, RISK_FREE_FEATURE: 0.003}
        rows = {_stock(n): {"a": float(n), **shared} for n in range(3)}
        forecast = model.predict(Observation(as_of=as_of, features=rows))
        # 평균의 예측은 0.01 + 0.2 × (-0.05 - 0.1) = -0.02, 종목의 몫은 -0.02, 0, 0.02다.
        assert [item.value for item in forecast.predictions.values()] == pytest.approx(
            [-0.043, -0.023, -0.003]
        )
        assert {item.confidence for item in forecast.predictions.values()} == {0.5}
        assert forecast.prediction_name == "forward_risk_premium_20d"

    @pytest.mark.parametrize("name", [UNIVERSE_RETURN_FEATURE, RISK_FREE_FEATURE])
    def test_rejects_different_shared_values(
        self, as_of: datetime, make_manifest: Callable[..., ModelManifest], name: str
    ) -> None:
        model = RiskPremiumModel(
            manifest=self._manifest(make_manifest), coefficients={"a": 0.04}, universe_return=FIT
        )
        rows = {
            _stock(n): {"a": 1.0, UNIVERSE_RETURN_FEATURE: 0.1, RISK_FREE_FEATURE: 0.1, name: n}
            for n in range(2)
        }
        with pytest.raises(ModelError, match="same for every instrument"):
            model.predict(Observation(as_of=as_of, features=rows))
        without = {stock: {"a": 1.0, UNIVERSE_RETURN_FEATURE: 0.1} for stock in rows}
        with pytest.raises(ValueError, match="missing features"):
            model.predict(Observation(as_of=as_of, features=without))

    def test_rejects_wrong_settings(self, make_manifest: Callable[..., ModelManifest]) -> None:
        def make(coefficients: Any = None, fit: Any = FIT, **overrides: Any) -> None:
            RiskPremiumModel(
                manifest=self._manifest(make_manifest, **overrides),
                coefficients={"a": 1.0} if coefficients is None else coefficients,
                universe_return=fit,
            )

        make()
        with pytest.raises(ValueError, match="must predict"):
            make(prediction_name="forward_excess_return_20d")
        with pytest.raises(ValueError, match="must have features"):
            make(features=("a", UNIVERSE_RETURN_FEATURE))
        with pytest.raises(ValueError, match="coefficients must be for"):
            make(coefficients={"a": 1.0, RISK_FREE_FEATURE: 1.0})
        with pytest.raises(ValueError, match="at least one"):
            make(coefficients={}, features=(UNIVERSE_RETURN_FEATURE, RISK_FREE_FEATURE))
        with pytest.raises(TypeError):
            make(fit=(0.0, 0.0, 0.0))


class TestTrainRiskPremiumModel:
    """train_risk_premium_model: 학습 기간 안의 자료만 쓴다.

    @doc: knowledge/semantic/design/Models.md#1072-학습과-오차
    """

    def test_fills_manifest_and_shares_coefficients(self) -> None:
        series = _series(_closes(0.0005))
        model = train_risk_premium_model(DAYS, series, rates=RATES, **TRAINING)
        relative = train_rank_linear_model(DAYS, series, **TRAINING)
        assert model.coefficients == relative.coefficients
        with_rates = train_rank_linear_model(DAYS, series, rates=RATES, **TRAINING)
        assert with_rates.coefficients == relative.coefficients
        assert with_rates.manifest == relative.manifest
        manifest = model.manifest
        assert manifest.name == "risk-premium-kr"
        assert manifest.prediction_name == RISK_PREMIUM_NAME
        assert manifest.features == (*FEATURE_NAMES, UNIVERSE_RETURN_FEATURE, RISK_FREE_FEATURE)
        assert manifest.training_period == relative.manifest.training_period
        metrics = manifest.evaluations[0].metrics
        assert metrics["day_count"] == 155
        assert 0 < metrics["universe_return_error_ratio"] <= 1 + 1e-12

    @pytest.mark.parametrize("uses_market_trend", [False, True])
    def test_prices_and_rates_after_end_change_nothing(self, uses_market_trend: bool) -> None:
        training = TRAINING | {"uses_market_trend": uses_market_trend}
        closes = _trending_closes()
        model = train_risk_premium_model(DAYS, _series(closes), rates=RATES, **training)
        changed = {
            stock: values[:301] + [Decimal(1 + int(stock.symbol))] * (int(stock.symbol) % 3 * 30)
            for stock, values in closes.items()
        }
        rates = {day: rate if day <= DAYS[300] else Decimal(99) for day, rate in RATES.items()}
        until_end = {day: rate for day, rate in RATES.items() if day <= DAYS[300]}
        short = train_risk_premium_model(DAYS, _series(closes), rates=until_end, **training)
        assert short.manifest == model.manifest
        other = train_risk_premium_model(DAYS, _series(changed), rates=rates, **training)
        assert other.universe_return == model.universe_return
        assert other.coefficients == model.coefficients
        assert other.manifest == model.manifest
        # 마지막 날의 종가는 정답으로 쓴다.
        changed[_stock(0)][300] *= 2
        last = train_risk_premium_model(DAYS, _series(changed), rates=rates, **training)
        assert last.universe_return != model.universe_return

    def test_market_trend_is_a_choice_and_off_by_default(self) -> None:
        series = _series(_trending_closes())
        train = {"rates": RATES, **TRAINING}
        average = train_risk_premium_model(DAYS, series, **train)
        trend = train_risk_premium_model(DAYS, series, **train, uses_market_trend=True)
        assert average.universe_return.slope == 0
        assert trend.universe_return.slope != 0
        assert average.universe_return.average_return == trend.universe_return.average_return
        assert average.coefficients == trend.coefficients
        period = {"start": DAYS[0], "end": DAYS[300]}
        assert measure_universe_return_error(average, DAYS, series, **period).ratio == 1
        ratio = measure_universe_return_error(trend, DAYS, series, **period).ratio
        assert ratio is not None and ratio < 1
        with pytest.raises(TypeError, match="bool"):
            train_risk_premium_model(DAYS, series, **train, uses_market_trend=1)

    def test_saved_model_tells_the_choice_even_without_slope(self, tmp_path: Path) -> None:
        series = _series(_closes(0.0005))
        names = []
        for uses_market_trend in (False, True):
            model = train_risk_premium_model(
                DAYS, series, rates=RATES, **TRAINING, uses_market_trend=uses_market_trend
            )
            assert model.universe_return.slope == 0
            folder = tmp_path / str(uses_market_trend)
            save_model(model, folder)
            names.append(load_model(folder).manifest.name)
        assert names == ["risk-premium-kr", "risk-premium-trend-kr"]

    def test_needs_rates(self) -> None:
        with pytest.raises(ValueError, match="no risk-free rate"):
            train_risk_premium_model(DAYS, _series(_closes(0.0)), rates={}, **TRAINING)

    def test_errors_in_training_and_validation(self) -> None:
        closes = _closes(0.0005)
        series = _series(closes)
        model = train_risk_premium_model(DAYS, series, rates=RATES, **TRAINING)
        training = measure_universe_return_error(
            model, DAYS, series, start=DAYS[0], end=DAYS[300]
        )
        metrics = model.manifest.evaluations[0].metrics
        assert training.ratio == metrics["universe_return_error_ratio"]
        period = {"start": DAYS[301], "end": DAYS[350]}
        validation = measure_universe_return_error(model, DAYS, series, **period)
        assert validation.day_count == 30
        assert validation.ratio is not None
        cut = _series({stock: values[:351] for stock, values in closes.items()})
        assert measure_universe_return_error(model, DAYS, cut, **period) == validation
        correlation = measure_rank_correlation(model, DAYS, series, rates=RATES, **period)
        relative = train_rank_linear_model(DAYS, series, **TRAINING)
        assert correlation.mean == pytest.approx(
            measure_rank_correlation(relative, DAYS, series, **period).mean
        )
        with pytest.raises(ValueError, match="missing features"):
            measure_rank_correlation(model, DAYS, series, **period)
        with pytest.raises(TypeError):
            measure_universe_return_error(relative, DAYS, series, **period)  # type: ignore[arg-type]

    def test_falling_market_is_all_cash(self) -> None:
        closes = _closes(-0.004)
        model = train_risk_premium_model(DAYS, _series(closes), rates=RATES, **TRAINING)
        result = _decide(model, closes, DAYS[350], RATES)
        assert result.weights == {}
        assert result.cash == {Currency.KRW: Decimal(1)}

    def test_rising_market_buys_until_the_rate_is_higher(self) -> None:
        closes = _closes(0.004)
        model = train_risk_premium_model(DAYS, _series(closes), rates=RATES, **TRAINING)
        assert len(_decide(model, closes, DAYS[350], RATES).weights) == 5
        # 20거래일에 약 8% 오르는 시장보다 더 주는 금리(28일에 약 23%)면 사지 않는다.
        high = dict.fromkeys(DAYS, Decimal(300))
        assert _decide(model, closes, DAYS[350], high).weights == {}

    def test_saved_model_decides_the_same(self, tmp_path: Path) -> None:
        closes = _closes(0.0005)
        model = train_risk_premium_model(DAYS, _series(closes), rates=RATES, **TRAINING)
        save_model(model, tmp_path / "1.0.0")
        loaded = load_model(tmp_path / "1.0.0")
        assert isinstance(loaded, RiskPremiumModel)
        assert loaded.universe_return == model.universe_return
        assert _decide(loaded, closes, DAYS[350], RATES) == _decide(
            model, closes, DAYS[350], RATES
        )
