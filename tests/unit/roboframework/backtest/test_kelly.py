"""켈리 참고 범위: 손으로 계산한 값, 한도와 0, 거래정지, 뒤의 시세, 실제 비중과 나란히.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
import statistics
from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest

from roboframework.backtest import KellyReference, PastMarketData, run_walk_forward, validation
from roboframework.backtest.kelly import MIN_RAW_DAYS, measure_kelly
from roboframework.models import Calibration, MarketShare, StockShare

HORIZON = 20


@pytest.fixture
def calibration() -> Calibration:
    """시장의 몫의 오차가 3%, 예측이 낮은 절반의 오차가 1%, 높은 절반이 4%인 보정.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    return Calibration(
        market=MarketShare(
            average=0.01, kept_share=0.5, error=0.03, variance=0.004, sample_count=24.0
        ),
        stock=StockShare(
            low_scale=1.0,
            high_scale=1.0,
            scale_t=3.0,
            bend_t=0.0,
            measured_slope=1.0,
            block_count=24,
            rank_errors=(0.01, 0.04),
        ),
    )


def _measure(
    source: object, calibration: Calibration, position: int, picks: dict, row: dict
) -> KellyReference:
    (found,) = measure_kelly(
        PastMarketData(source, source.days[-1]),
        {source.days[position]: picks},
        {source.days[position]: row},
        calibration,
        horizon_days=HORIZON,
        stock_shares={source.days[position + 1]: 0.7},
    )
    return found


def test_range_is_calculated_by_hand(
    market_data: Callable, random_walk: Callable, calibration: Calibration
) -> None:
    """위는 μ ÷ (σ² + e²), 아래는 그 절반이고, 그날 뒤의 시세는 값을 바꾸지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    prices, other = random_walk(4, 120), random_walk(4, 120, seed=9)
    items = list(prices)
    # 넷 가운데 높은 둘을 골랐다. 둘 다 오차가 4%인 묶음이다.
    row = dict(zip(items, (-0.01, 0.0, 0.002, 0.004), strict=True))
    picks = {items[2]: Decimal("0.05"), items[3]: Decimal("0.05")}
    source = market_data(prices)
    found = _measure(source, calibration, 100, picks, row)

    daily = [
        statistics.fmean(prices[item][day][1] / prices[item][day - 1][1] - 1 for item in picks)
        for day in range(41, 101)
    ]
    variance = statistics.variance(daily) * HORIZON
    error = math.hypot(0.03, 0.04)
    upper = 0.003 / (variance + error**2)
    assert 0 < upper < 1
    assert found == KellyReference(
        day=source.days[100],
        chosen_stock_share=0.1,
        portfolio_stock_share=0.7,
        lower=pytest.approx(upper / 2),
        upper=pytest.approx(upper),
        raw_lower=pytest.approx(upper / 2),
        raw_upper=pytest.approx(upper),
        premium=pytest.approx(0.003),
        error=pytest.approx(error),
        variance=pytest.approx(variance),
    )
    changed = {item: series[:101] + other[item][101:] for item, series in prices.items()}
    assert _measure(market_data(changed), calibration, 100, picks, row) == found


def test_range_stops_at_one_and_zero(
    market_data: Callable, random_walk: Callable, calibration: Calibration
) -> None:
    """예측이 아주 높아도 1을 넘지 않고, 고른 것이 없거나 예측이 0 이하면 0이다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    source = market_data(random_walk(2, 120))
    items = list(source.prices)
    weights = dict.fromkeys(items, Decimal("0.05"))
    high = _measure(source, calibration, 100, weights, dict.fromkeys(items, 0.5))
    assert (high.lower, high.upper) == (0.5, 1.0)
    # 자르기 전의 값은 그대로 남는다.
    assert high.raw_upper == pytest.approx(0.5 / (high.variance + high.error**2)) and high.raw_upper > 1
    assert high.raw_lower == high.raw_upper / 2
    low = _measure(source, calibration, 100, weights, dict.fromkeys(items, -0.01))
    assert (low.lower, low.upper, low.raw_lower, low.raw_upper) == (0.0,) * 4
    none = _measure(source, calibration, 100, {}, dict.fromkeys(items, -0.01))
    assert (none.lower, none.upper, none.premium, none.chosen_stock_share) == (0.0, 0.0, None, 0.0)
    assert (none.raw_lower, none.raw_upper) == (0.0, 0.0)


@pytest.mark.parametrize(("listed", "is_measured"), [(101 - MIN_RAW_DAYS, False), (100 - MIN_RAW_DAYS, True)])
def test_a_raw_value_from_few_days_is_not_measured(
    market_data: Callable, random_walk: Callable, calibration: Calibration, listed: int, is_measured: bool
) -> None:
    """일수익률이 MIN_RAW_DAYS보다 적으면 자르기 전의 값만 없고, 있던 범위는 그대로다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    prices = random_walk(1, 120)
    (item,) = prices
    prices[item][:listed] = [None] * listed
    found = _measure(market_data(prices), calibration, 100, {item: Decimal("0.05")}, {item: 0.01})
    assert found.upper is not None and found.lower == found.upper / 2
    assert (found.raw_upper is not None) is (found.raw_lower is not None) is is_measured


def test_a_raw_value_with_almost_no_risk_is_not_measured(
    market_data: Callable, random_walk: Callable, calibration: Calibration
) -> None:
    """멈춘 종목뿐이라 분산이 0이어도 오차가 있으면 내고, 한도를 넘거나 위험이 0이면 없다. 있던 범위는 1에서 멈춘다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    prices = random_walk(1, 120)
    (item,) = prices
    prices[item][41:] = [None] * 79
    source = market_data(prices)

    def measure(error: float) -> KellyReference:
        changed = replace(
            calibration,
            market=replace(calibration.market, error=error),
            stock=replace(calibration.stock, rank_errors=(0.0, 0.0)),
        )
        return _measure(source, changed, 100, {item: Decimal("0.05")}, {item: 0.01})

    fair = measure(0.03)
    assert fair.variance == 0 and fair.raw_upper == pytest.approx(0.01 / 0.03**2)
    for error in (0.0, 1e-200, 0.0099):
        found = measure(error)
        assert (found.lower, found.upper, found.raw_lower, found.raw_upper) == (0.5, 1.0, None, None)
    assert measure(0.0101).raw_upper == pytest.approx(0.01 / 0.0101**2)


def test_the_range_changes_no_trade(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """범위가 터무니없어도 예측, 백테스트, 견준 성과가 같다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    source = market_data(random_walk(12, 280))

    def call() -> object:
        return run_walk_forward(
            data=source, as_of=source.days[-1] + timedelta(days=100),
            experiment=experiment(training_days=90, calibration="evidence"), settings=settings(tranche_count=2),
        )  # fmt: skip

    def absurd(*arguments: object, **options: object) -> tuple[KellyReference, ...]:
        return tuple(replace(item, raw_lower=1e9, raw_upper=2e9) for item in measure_kelly(*arguments, **options))

    plain = call()
    monkeypatch.setattr(validation, "measure_kelly", absurd)
    changed = call()
    assert changed.folds[0].kelly[0].raw_upper == 2e9
    assert changed.whole.backtest == plain.whole.backtest and changed.predictions.fingerprint == plain.predictions.fingerprint
    assert changed.comparison == plain.comparison
    assert [replace(fold, kelly=None) for fold in changed.folds] == [replace(fold, kelly=None) for fold in plain.folds]


def test_halted_days_are_still_and_unlisted_days_are_left_out(
    market_data: Callable, random_walk: Callable, calibration: Calibration
) -> None:
    """멈춘 날은 0으로 세고, 상장 전에는 다른 종목만으로 계산한다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    prices = random_walk(2, 120)
    halted, young = list(prices)
    prices[halted][80:90] = [None] * 10
    prices[young][:70] = [None] * 70
    source = market_data(prices)
    weights = dict.fromkeys(prices, Decimal("0.05"))
    found = _measure(source, calibration, 100, weights, dict.fromkeys(prices, 0.003))

    daily = []
    for day in range(41, 101):
        values = []
        if 80 <= day < 90:
            values.append(0.0)
        else:
            before = 79 if day == 90 else day - 1
            values.append(prices[halted][day][1] / prices[halted][before][1] - 1)
        if day > 70:
            values.append(prices[young][day][1] / prices[young][day - 1][1] - 1)
        daily.append(statistics.fmean(values))
    assert found.variance == pytest.approx(statistics.variance(daily) * HORIZON)


def test_experiment_shows_the_range_next_to_the_real_share(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """크기를 맞춘 실험의 고르는 날마다 있고, 맞추지 않는 실험에는 없다.

    @doc: knowledge/semantic/design/Backtest.md#610-켈리-참고-범위
    """
    source = market_data(random_walk(12, 280))

    def call(**changes: object) -> object:
        return run_walk_forward(
            data=source,
            as_of=source.days[-1] + timedelta(days=100),
            experiment=experiment(training_days=90, **changes),
            settings=settings(tranche_count=2),
        )

    result = call(calibration="evidence")
    assert all(item.kelly is None for item in call().folds)
    records = {record.day: record for record in result.whole.backtest.records}
    position = source.days.index
    for item in result.folds:
        days = [position(one.day) for one in item.kelly]
        first, last = position(item.fold.validation_start), position(item.fold.validation_end)
        # 5일을 나누면 다섯 몫이라 날마다 고른다.
        assert days == list(range(first, last + 1))
        for one in item.kelly:
            row = result.predictions.on(one.day)
            chosen = sorted((value for value in row.values() if value > 0), reverse=True)[:3]
            assert one.chosen_stock_share == pytest.approx(len(chosen) / 3, abs=1e-5)
            assert 0 <= one.lower == one.upper / 2 <= 0.5
            assert (one.upper > 0) is bool(chosen)
            if one.raw_upper is not None:
                assert one.upper == min(1, one.raw_upper) and one.raw_lower == one.raw_upper / 2
            after = position(one.day) + 1
            if after > position(result.split.open_end):
                assert one.portfolio_stock_share is None
            else:
                record = records[source.days[after]]
                assert one.portfolio_stock_share == pytest.approx(
                    float(1 - record.cash / record.equity)
                )
