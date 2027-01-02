"""관문의 값을 재는 실행: 씨앗마다의 수익, 지수와 초과수익, 가짜 알파 배율, 폐지 검사, 날마다의 수익 파일.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import json
import random
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import DELISTED_HALT_DAYS, DailyQuote, PastMarketData, PortfolioSpec, PredictionTable
from roboframework.backtest.comparison import EqualWeightStrategy
from roboframework.backtest.gate_measure import (
    LIQUIDATION_BARS,
    check_delistings,
    estimate_null_scale,
    excess_mean,
    index_returns,
    market_adjusted,
    measure_account,
    measure_strategies,
    measure_table,
    period_days,
)
from roboframework.backtest.holdout import read_returns, write_returns
from roboframework.backtest.references import InverseVolatilityStrategy
from roboframework.features import risk_premium_name
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import EqualWeightRule
from roboframework.storage import StorageError

from .conftest import FakeMarketData, make_quote

HORIZON = 5
GONE = "gone"
X = Instrument(market=Market.KR, symbol="000009", asset_class=AssetClass.STOCK)


class _Rows(FakeMarketData):
    """GONE인 날에는 종목의 행이 없는 시세."""

    def quotes(self, day: date) -> dict[Instrument, DailyQuote]:
        offset = self.days.index(day)
        return {
            item: make_quote(item, day, series[offset])
            for item, series in self.prices.items()
            if series[offset] != GONE
        }


def _table(days: list[date], values: Callable[[int, Instrument], float], items: list[Instrument]) -> PredictionTable:
    return PredictionTable(
        prediction_name=risk_premium_name(HORIZON),
        days={day: {item: values(offset, item) for item in items} for offset, day in enumerate(days)},
    )


def test_measure_runs_every_seed_and_keeps_the_index_apart(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """씨앗마다 날마다의 수익을 내고, 초과수익은 씨앗 평균에서 지수 수익률을 뺀 것이다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    prices = random_walk(6, 80)
    data = market_data(prices, index=[100 + offset for offset in range(80)])
    chosen = settings(fill_model="uniform", fill_seeds=3)
    days = period_days(data, data.days[40], data.days[70], horizon_days=HORIZON, settings=chosen)
    items = sorted(prices, key=lambda item: item.symbol)
    table = _table(days, lambda offset, item: float(items.index(item) + 1), items)
    measure = measure_table(
        data, table, horizon_days=HORIZON, settings=chosen, start=data.days[40], end=data.days[70]
    )

    assert len(measure.seed_returns) == 3
    assert all(seed.keys() == measure.benchmark.keys() for seed in measure.seed_returns)
    assert len(measure.annual_costs) == 3
    index = index_returns(measure.backtest)
    first = data.days[40]
    assert index[first] == pytest.approx(140 / 139 - 1)
    excess = excess_mean(measure)
    mean = sum(seed[first] for seed in measure.seed_returns) / 3
    assert excess[first] == pytest.approx(mean - index[first])
    assert set(measure.returns_document()) == {"start", "end", "seed_returns", "benchmark", "annual_costs"}


def test_market_adjusted_removes_the_basket_share() -> None:
    """바구니를 두 배로 따라간 수익에서 시장 몫을 빼면 절편만 남는다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    days = [date(2024, 1, day) for day in range(1, 11)]
    benchmark = {day: (-1) ** day.day * 0.01 * day.day for day in days}
    returns = {day: 2 * value + 0.001 for day, value in benchmark.items()}
    adjusted = market_adjusted(returns, benchmark)
    assert all(value == pytest.approx(0.001) for value in adjusted.values())
    with pytest.raises(ValueError, match="same days"):
        market_adjusted(returns, dict(list(benchmark.items())[1:]))


def test_null_scale_grows_with_persistent_predictions() -> None:
    """정답이 겹칠 때 이웃한 날에 닮은 예측은 짧게 깎은 t값이 부풀어 배율이 1보다 크다. 같은 입력이면 같다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    items = [Instrument(market=Market.KR, symbol=f"{n:06d}", asset_class=AssetClass.STOCK) for n in range(20)]
    days = [date(2020, 1, 1) + timedelta(days=offset) for offset in range(120)]
    generator = random.Random(3)
    # 정답이 20일씩 겹쳐 이웃한 날에 닮는다(겹치는 정답과 같다).
    shocks = [{item: generator.gauss(0, 1) for item in items} for _ in range(len(days) + 20)]
    returns = {
        day: {item: sum(shock[item] for shock in shocks[offset : offset + 20]) for item in items}
        for offset, day in enumerate(days)
    }
    steady = {item: generator.gauss(0, 1) for item in items}
    persistent = PredictionTable(prediction_name="p", days={day: dict(steady) for day in days})
    fresh = PredictionTable(
        prediction_name="p", days={day: {item: generator.gauss(0, 1) for item in items} for day in days}
    )
    high = estimate_null_scale(persistent, returns, lag=1, count=20)
    low = estimate_null_scale(fresh, returns, lag=1, count=20)
    assert high > 1.5 > low
    assert estimate_null_scale(persistent, returns, lag=1, count=20) == high
    assert estimate_null_scale(persistent, dict(list(returns.items())[:2]), lag=1) == 1.0


def _delisting_data(rows: list[object]) -> tuple[_Rows, list[Instrument]]:
    others = [Instrument(market=Market.KR, symbol=f"{n:06d}", asset_class=AssetClass.STOCK) for n in range(4)]
    prices: dict[Instrument, list[object]] = {
        item: [(100 + number, 101 + number + offset % 2) for offset in range(len(rows))]
        for number, item in enumerate(others)
    }
    prices[X] = rows
    return _Rows(prices), [*others, X]


def test_buying_in_the_liquidation_window_is_counted(settings: Callable) -> None:
    """폐지 앞 마지막 일곱 봉 안에 산 것을 정리매매 안의 매수로 센다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    rows = [(100, 100)] * 30 + [(100, 60 - offset) for offset in range(11)] + [GONE] * 19
    data, items = _delisting_data(rows)
    chosen = settings(holding_count=1)
    start, end = data.days[20], data.days[59]
    days = period_days(data, start, end, horizon_days=HORIZON, settings=chosen)
    # X만 33번째 날부터 0보다 큰 값을 받아 정리매매 안에서만 산다.
    table = _table(
        days,
        lambda offset, item: 1.0 if item == X and data.days.index(days[offset]) >= 33 else -1.0,
        items,
    )
    measure = measure_table(data, table, horizon_days=HORIZON, settings=chosen, start=start, end=end)
    check = check_delistings(
        data, measure.backtest, table=table, returns={}, answer_days=HORIZON, start=start, end=end
    )
    assert LIQUIDATION_BARS == 7
    assert check.liquidation_buy_count >= 1
    assert check.liquidation_pnl < 0
    assert check.liquidation_share > 0
    assert check.rewritten_row_count == 0
    assert check.to_document()["liquidation_buy_count"] == check.liquidation_buy_count


def test_answers_through_a_long_halt_before_delisting_become_minus_one(settings: Callable) -> None:
    """마지막 거래 뒤 40거래일을 넘게 정지된 채 끝난 종목의 정답은, 정답의 날이 정지 안이면 −1로 바꿔 잰다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    rows = [(100, 100)] * 31 + [None] * (DELISTED_HALT_DAYS + 5) + [GONE] * 10
    data, items = _delisting_data(rows)
    chosen = settings()
    start, end = data.days[10], data.days[40]
    days = period_days(data, start, end, horizon_days=HORIZON, settings=chosen)
    table = _table(days, lambda offset, item: -1.0, items)
    measure = measure_table(data, table, horizon_days=HORIZON, settings=chosen, start=start, end=end)
    returns: Mapping[date, Mapping[Instrument, float]] = {
        data.days[10]: {item: 0.01 * n for n, item in enumerate(items)},
        data.days[27]: {item: 0.01 * n for n, item in enumerate(items)},
    }
    check = check_delistings(
        data, measure.backtest, table=table, returns=returns, answer_days=HORIZON, start=start, end=end
    )
    # 27번째 날의 정답(32번째 날)은 정지 안이다. 10번째 날의 정답은 거래 중이다.
    assert check.rewritten_row_count == 1
    assert check.rewritten_daily_ic is not None
    assert check.liquidation_buy_count == 0


class TestReturnsFile:
    """write_returns와 read_returns: 원자적으로 한 번만 쓰고, 없으면 None, 깨졌으면 StorageError.

    @doc: knowledge/semantic/design/Backtest.md#74-관문의-값으로-판정하기
    """

    @pytest.fixture
    def measure(self, market_data: Callable, random_walk: Callable, settings: Callable) -> object:
        prices = random_walk(6, 60)
        data = market_data(prices)
        chosen = settings()
        start, end = data.days[40], data.days[55]
        days = period_days(data, start, end, horizon_days=HORIZON, settings=chosen)
        items = sorted(prices, key=lambda item: item.symbol)
        table = _table(days, lambda offset, item: float(items.index(item) + 1), items)
        return measure_table(data, table, horizon_days=HORIZON, settings=chosen, start=start, end=end)

    def test_round_trip_and_no_overwrite(self, measure: object, tmp_path: Path) -> None:
        path = tmp_path / "returns" / "a.json"
        write_returns(path, measure)
        found = read_returns(path)
        assert found["seed_returns"] == [dict(seed) for seed in measure.seed_returns]
        assert found["benchmark"] == dict(measure.benchmark)
        assert found["annual_costs"] == list(measure.annual_costs)
        with pytest.raises(ValueError, match="already exists"):
            write_returns(path, measure)
        assert [item.name for item in path.parent.iterdir()] == ["a.json"]

    def test_missing_is_none_and_broken_is_an_error(self, measure: object, tmp_path: Path) -> None:
        assert read_returns(tmp_path / "missing.json") is None
        broken = tmp_path / "broken.json"
        broken.write_text("{", encoding="utf-8")
        with pytest.raises(StorageError):
            read_returns(broken)
        path = tmp_path / "a.json"
        write_returns(path, measure)
        content = json.loads(path.read_text(encoding="utf-8"))
        content["annual_costs"] = []
        path.write_text(json.dumps(content), encoding="utf-8")
        with pytest.raises(StorageError, match="do not match"):
            read_returns(path)


def test_an_account_of_two_portfolios_and_what_the_watched_one_could_not_buy(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """합친 계좌는 1,000만 원으로 씨앗마다 돌리고, 한 주가 몫보다 비싼 종목은 사지 못한 몫으로 드러난다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    prices = random_walk(6, 80)
    data = market_data(prices)
    chosen = settings(fill_model="uniform", fill_seeds=2)
    first, *rest = sorted(prices, key=lambda item: item.symbol)

    def spec(name: str, items: list[Instrument]) -> PortfolioSpec:
        return PortfolioSpec(name=name, make=lambda _: [EqualWeightStrategy(lambda market: items, rebalance_days=5)])

    period = {"settings": chosen, "start": data.days[40], "end": data.days[70]}
    specs = [spec("one", [first]), spec("two", rest)]
    found = measure_account(data, specs, EqualWeightRule(), rebalance_days=5, watch="two", **period)
    assert len(found.seed_returns) == 2 and found.seed_returns[0] != found.seed_returns[1]
    assert all(seed.keys() == found.benchmark.keys() for seed in found.seed_returns)
    assert found.unbought_share is not None and 0 <= found.unbought_share < 0.2
    assert measure_account(data, specs, EqualWeightRule(), rebalance_days=5, **period).unbought_share is None
    again = measure_strategies(data, specs[0].make({}), **period)
    small = measure_strategies(data, specs[0].make({}), initial_cash=Decimal(1), **period)
    assert any(again.seed_returns[0].values()) and not any(small.seed_returns[0].values())


def test_inverse_volatility_weights(market_data: Callable, random_walk: Callable) -> None:
    """변동성이 큰 종목일수록 적게 담고 비중의 합은 1을 넘지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#68-견줄-기준
    """
    calm, wild = sorted(random_walk(2, 120), key=lambda item: item.symbol)
    prices = {
        calm: [(1000 + 10 * (number % 2),) * 2 for number in range(120)],
        wild: [(1000 + 30 * (number % 2),) * 2 for number in range(120)],
    }
    data = market_data(prices)
    target = InverseVolatilityStrategy(rebalance_days=5).decide(PastMarketData(data, data.days[-1]))
    assert float(target.weights[calm] / target.weights[wild]) == pytest.approx(2.97, abs=0.05)
    assert 1 - Decimal("1e-11") < sum(target.weights.values()) <= 1
