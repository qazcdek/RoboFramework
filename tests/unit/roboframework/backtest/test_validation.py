"""워크포워드 실행: 구간마다의 결과, 홀드아웃과 검증 시세의 차단, 설정 검사.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import WalkForwardResult, run_walk_forward
from roboframework.features import FEATURE_WINDOW, PREDICTION_DAYS
from roboframework.models import train_rank_linear_model

# 홀드아웃 140일과 간격 167일을 떼면 393일이 열리고, 구간 둘이 나온다.
DAYS = 700


@pytest.fixture
def run(fake_policy: Callable) -> Callable[..., WalkForwardResult]:
    """작은 설정으로 워크포워드를 실행하는 함수.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    def call(source: object, **overrides: object) -> WalkForwardResult:
        # 마지막 날이 든 분기의 다음 분기라 모든 날이 쓸 수 있는 기간이다.
        arguments = {
            "data": source,
            "as_of": source.days[-1] + timedelta(days=100),
            "train": train_rank_linear_model,
            "policy": fake_policy(),
            "training_days": 160,
            "validation_days": 25,
            "rebalance_days": 10,
            "initial_cash": Decimal(10_000_000),
            "cost_model": ZeroCostModel(),
        }
        return run_walk_forward(**(arguments | overrides))

    return call


def test_each_fold_is_trained_and_backtested(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """구간마다 모델, 순위 상관, 지표, 지수와 견준 값이 있고 홀드아웃은 요청하지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(8, DAYS), index=[1000 + day for day in range(DAYS)])
    result = run(source)

    assert result.rebalance_days == 10
    assert (result.policy_name, result.policy_version) == ("fake-policy", "2.0.0")
    assert result.split.gap_days == FEATURE_WINDOW + PREDICTION_DAYS
    assert max(source.requested) == result.split.open_end < result.split.holdout_start
    assert len(result.folds) == 2
    for number, item in enumerate(result.folds, start=1):
        fold = item.fold
        assert (item.model_name, item.model_version) == ("momentum-kr", f"0.0.{number}")
        training = item.training_correlation.daily
        assert fold.training_start <= min(training)
        assert max(training) == fold.training_end - timedelta(days=PREDICTION_DAYS)
        assert item.model.manifest.evaluations[0].metrics[
            "mean_rank_correlation"
        ] == pytest.approx(item.training_correlation.mean)
        validation = [
            fold.validation_start + timedelta(days=offset) for offset in range(25 - PREDICTION_DAYS)
        ]
        assert list(item.validation_correlation.daily) == validation
        records = item.backtest.records
        assert (records[0].day, records[-1].day) == (fold.validation_start, fold.validation_end)
        assert item.backtest.trades
        start = source.days.index(fold.validation_start) - 1
        assert item.index_return == pytest.approx((1025 + start) / (1000 + start) - 1)
        assert item.total_return == pytest.approx(float(records[-1].equity) / 10_000_000 - 1)
        assert item.excess_return == item.total_return - item.index_return


def test_validation_prices_do_not_change_the_model(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """학습 구간 뒤의 시세를 모두 바꿔도 계수가 같고 검증 결과만 바뀐다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    prices, other = random_walk(8, DAYS), random_walk(8, DAYS, seed=2)
    source = market_data(prices)
    before = run(source).folds[0]
    stop = source.days.index(before.fold.training_end) + 1
    changed = {i: series[:stop] + other[i][stop:] for i, series in prices.items()}
    after = run(market_data(changed)).folds[0]

    assert after.model.coefficients == before.model.coefficients
    assert after.training_correlation == before.training_correlation
    assert after.validation_correlation != before.validation_correlation
    assert after.backtest != before.backtest


def test_any_training_function_sees_only_the_training_period(
    market_data: Callable, random_walk: Callable, run: Callable, fake_model: Callable
) -> None:
    """다른 학습 함수로 바꿀 수 있고, 넘긴 시세는 학습 구간에서 끝난다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    calls = []

    def train(
        trading_days: list[date], series: dict, *, start: date, end: date, version: str
    ) -> object:
        calls.append((trading_days, series, start, end))
        return fake_model(version)

    source = market_data(random_walk(4, DAYS))
    result = run(source, train=train)

    assert [item.model_version for item in result.folds] == ["0.0.1", "0.0.2"]
    assert len(calls) == 2
    for (days, series, start, end), item in zip(calls, result.folds, strict=True):
        assert (start, end) == (item.fold.training_start, item.fold.training_end)
        assert days[-1] == end
        assert all(one.days[-1] == end for one in series.values())
        first = source.days.index(start)
        assert days[0] == source.days[max(first - FEATURE_WINDOW + 1, 0)]


def test_wrong_settings_fail_before_training(
    market_data: Callable, random_walk: Callable, run: Callable, fake_model: Callable
) -> None:
    """설정이 틀리면 시세를 읽거나 학습하기 전에 멈춘다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(1, DAYS))
    for change, error in (
        ({"train": None}, TypeError),
        ({"policy": fake_model()}, TypeError),
        ({"initial_cash": Decimal(0)}, ValueError),
        ({"validation_days": PREDICTION_DAYS}, ValueError),
        ({"rebalance_days": 0}, ValueError),
        ({"rebalance_days": FEATURE_WINDOW + PREDICTION_DAYS + 1}, ValueError),
        ({"training_days": DAYS}, ValueError),
    ):
        with pytest.raises(error):
            run(source, **change)
    assert source.requested == []
    with pytest.raises(TypeError, match="train must return"):
        run(source, train=lambda *args, **options: None)
