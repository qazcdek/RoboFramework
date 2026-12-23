"""체결 모델: 뽑는 가격, 씨앗 여럿의 값, 실행기가 뽑은 가격에 체결함, 연구 설정의 체결 값.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from decimal import Decimal

import pytest

from roboframework.allocation import RateCostModel, TradeSide
from roboframework.backtest import (
    OPEN_FILL,
    FillModel,
    ResearchSettings,
    measure_spread,
    run_backtest,
    run_tranches,
)
from roboframework.market import Bar, BarInterval, Market

from .conftest import A, B, DAY0, FakeMarketData, FakeStrategy, make_quote


def _bar(opening: int, high: int, low: int, close: int, day: date = DAY0) -> Bar:
    return Bar(
        instrument=A,
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(0), tzinfo=Market.KR.timezone),
        open=Decimal(opening),
        high=Decimal(high),
        low=Decimal(low),
        close=Decimal(close),
        volume=Decimal(1000),
    )


def test_drawn_prices_stay_in_the_bar_and_repeat() -> None:
    """뽑은 가격은 저가~고가 안의 원 단위이고, 씨앗·날·종목·방향으로만 정해진다.

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """
    bar = _bar(10_000, 10_500, 9_400, 10_200)
    for kind in ("triangular", "uniform"):
        prices = []
        for offset in range(400):
            day = DAY0 + timedelta(days=offset)
            for side in TradeSide:
                price = FillModel(kind=kind, seed=3).price(day=day, instrument=A, side=side, bar=bar)
                assert Decimal(9_400) <= price <= Decimal(10_500) and price == price.to_integral_value()
                assert price == FillModel(kind=kind, seed=3).price(day=day, instrument=A, side=side, bar=bar)
                prices.append(float(price))
        mean = sum(prices) / len(prices)
        # 삼각 분포의 평균은 (저가 + 시가 + 고가) ÷ 3, 균등은 (저가 + 고가) ÷ 2다.
        expected = (9_400 + 10_000 + 10_500) / 3 if kind == "triangular" else (9_400 + 10_500) / 2
        assert abs(mean - expected) < 40
    model = FillModel(kind="triangular", seed=3)
    buys = {
        model.price(day=DAY0 + timedelta(days=n), instrument=A, side=TradeSide.BUY, bar=bar) for n in range(50)
    }
    assert len(buys) > 10
    assert model.price(day=DAY0, instrument=A, side=TradeSide.BUY, bar=bar) != model.price(
        day=DAY0, instrument=B, side=TradeSide.BUY, bar=bar
    ) or model.price(day=DAY0, instrument=A, side=TradeSide.SELL, bar=bar) != model.price(
        day=DAY0, instrument=A, side=TradeSide.BUY, bar=bar
    )
    others = [
        FillModel(kind="triangular", seed=seed).price(day=DAY0, instrument=A, side=TradeSide.BUY, bar=bar)
        for seed in range(10)
    ]
    assert len(set(others)) > 3
    # 시가 모델, 한 가격뿐인 봉(잠긴 날), 저가·고가가 없는 봉은 시가다.
    assert OPEN_FILL.price(day=DAY0, instrument=A, side=TradeSide.BUY, bar=bar) == Decimal(10_000)
    locked = _bar(13_000, 13_000, 13_000, 13_000)
    assert model.price(day=DAY0, instrument=A, side=TradeSide.BUY, bar=locked) == Decimal(13_000)
    missing = _bar(10_000, 10_000, 0, 10_000)
    assert model.price(day=DAY0, instrument=A, side=TradeSide.SELL, bar=missing) == Decimal(10_000)
    with pytest.raises(ValueError):
        FillModel(kind="close")
    with pytest.raises(TypeError):
        FillModel(kind="uniform", seed=True)
    assert model.with_seed(4) == FillModel(kind="triangular", seed=4)


def test_spread_over_seeds() -> None:
    """씨앗마다의 값의 평균과 표본 표준편차. 시가 하나면 없다.

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """
    fills = [FillModel(kind="uniform", seed=seed) for seed in range(3)]
    spread = measure_spread(fills, {"reward": [1.0, 2.0, 3.0]})
    assert spread.kind == "uniform" and spread.seeds == (0, 1, 2)
    assert spread.values["reward"].mean == 2.0 and spread.values["reward"].spread == 1.0
    assert spread.to_document() == {
        "kind": "uniform", "seeds": [0, 1, 2], "reward": {"values": [1.0, 2.0, 3.0], "mean": 2.0, "spread": 1.0},
    }  # fmt: skip
    assert measure_spread([OPEN_FILL], {"reward": [1.0]}) is None
    assert measure_spread(fills[:1], {"reward": [1.5]}).values["reward"].spread == 0.0
    with pytest.raises(ValueError):
        measure_spread(fills, {"reward": [1.0]})


class _WideMarketData(FakeMarketData):
    """봉의 고가를 시가·종가의 큰 쪽보다 6%, 저가를 작은 쪽보다 6% 넓힌 시세."""

    def quotes(self, day: date) -> dict:
        found = {}
        for instrument, quote in super().quotes(day).items():
            bar = quote.bar
            if bar is not None:
                bar = replace(
                    bar,
                    high=(bar.high * Decimal("1.06")).to_integral_value(),
                    low=(bar.low * Decimal("0.94")).to_integral_value(),
                )
            found[instrument] = replace(quote, bar=bar)
        return found


def _switching(days: int) -> tuple[FakeMarketData, FakeStrategy]:
    """두 종목을 날마다 번갈아 모두 사는 전략과 넓은 봉의 시세."""
    prices = {
        A: [(10_000 + 37 * n % 900, 10_100 + 53 * n % 700) for n in range(days)],
        B: [(20_000 + 71 * n % 1500, 19_900 + 29 * n % 1300) for n in range(days)],
    }
    data = _WideMarketData(prices)
    strategy = FakeStrategy(lambda market: {A if len(market.trading_days()) % 2 else B: "1"})
    return data, strategy


def test_the_runner_fills_at_drawn_prices(market_data: Callable, strategy: Callable) -> None:
    """open은 지금 결과와 같고, 뽑는 모델은 같은 씨앗이면 같으며, 주식 수는 시가로 정하고 현금은 음수가 되지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """
    data, chooser = _switching(40)
    costs = RateCostModel(
        buy_fee_rate=Decimal("0.00015"), sell_fee_rate=Decimal("0.00015"), sell_tax_rate=Decimal("0.0018")
    )
    common = {
        "data": data, "strategy": chooser, "start": data.days[1], "end": data.days[-1],
        "initial_cash": Decimal(10_000_000), "cost_model": costs, "skip_threshold": Decimal(0),
    }  # fmt: skip
    plain = run_backtest(**common)
    assert run_backtest(**common, fill=OPEN_FILL) == plain
    for kind in ("triangular", "uniform"):
        drawn = run_backtest(**common, fill=FillModel(kind=kind, seed=1))
        assert drawn == run_backtest(**common, fill=FillModel(kind=kind, seed=1))
        assert drawn.records != plain.records
        assert drawn.records != run_backtest(**common, fill=FillModel(kind=kind, seed=2)).records
        assert all(record.cash >= 0 for record in drawn.records)
        # 날마다의 거래 금액이 시가가 아닌 뽑은 가격으로 잰 것이다.
        for record in drawn.records:
            traded = drawn.trades.get(record.day, {})
            quotes = data.quotes(record.day)
            for instrument, quantity in traded.items():
                bar = quotes[instrument].bar
                assert bar.low * abs(quantity) <= (record.buy_amount if quantity > 0 else record.sell_amount)
                assert (record.buy_amount if quantity > 0 else record.sell_amount) <= bar.high * abs(quantity)
    # 몫으로 나눠도 같은 모델을 받는다.
    tranches = run_tranches(
        data=data, strategies=[chooser, chooser], start=data.days[1], end=data.days[-1],
        initial_cash=Decimal(10_000_000), cost_model=costs, skip_threshold=Decimal(0),
        fill=FillModel(kind="triangular", seed=1),
    )  # fmt: skip
    assert all(record.cash >= 0 for record in tranches.records)
    with pytest.raises(TypeError, match="fill"):
        run_backtest(**common, fill="triangular")


class _UpperMarketData(FakeMarketData):
    """저가가 시가이고 고가가 시가보다 10% 높은 시세. 사는 가격이 늘 시가 이상이다."""

    def quotes(self, day: date) -> dict:
        found = {}
        for instrument, quote in super().quotes(day).items():
            bar = quote.bar
            found[instrument] = replace(
                quote, bar=replace(bar, low=bar.open, high=max(bar.close, bar.open * Decimal("1.1")))
            )
        return found


def test_buys_are_cut_when_the_cash_runs_short() -> None:
    """시가로 정한 수량을 더 비싸게 사면 돈이 모자라므로 사는 수량을 줄이고, 현금은 음수가 되지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#521-체결-모델
    """
    data = _UpperMarketData({A: [(10_000, 10_000)] * 4, B: [(5_000, 5_000)] * 4})
    chooser = FakeStrategy(lambda market: {A: "0.7", B: "0.3"})
    common = {
        "data": data, "strategy": chooser, "start": data.days[1], "end": data.days[-1],
        "initial_cash": Decimal(1_000_000), "skip_threshold": Decimal(0),
        "cost_model": RateCostModel(
            buy_fee_rate=Decimal("0.001"), sell_fee_rate=Decimal(0), sell_tax_rate=Decimal(0)
        ),
    }  # fmt: skip
    plain = run_backtest(**common)
    first = data.days[1]
    for seed in range(5):
        drawn = run_backtest(**common, fill=FillModel(kind="uniform", seed=seed))
        bought = drawn.trades[first]
        assert sum(bought.values()) < sum(plain.trades[first].values())
        assert all(0 < bought[i] <= plain.trades[first][i] for i in bought)
        assert all(record.cash >= 0 for record in drawn.records)


def test_research_settings_carry_the_fill_model(settings: Callable) -> None:
    """open이면 앞의 글과 id가 같고, 다른 모델은 id에 들며 씨앗들을 낸다.

    @doc: knowledge/semantic/design/Backtest.md#65-researchsettings
    """
    plain = settings()
    assert plain.fills() == (OPEN_FILL,)
    assert "fill_model" not in json.loads(plain.to_json())
    drawn = settings(fill_model="triangular", fill_seeds=3)
    assert drawn.id != plain.id and drawn.id != settings(fill_model="triangular").id
    assert drawn.fills() == tuple(FillModel(kind="triangular", seed=seed) for seed in range(3))
    assert ResearchSettings.from_json(drawn.to_json()) == drawn
    document = json.loads(plain.to_json())
    assert ResearchSettings.from_json(json.dumps(document | {"fill_model": "open"})) == plain
    with pytest.raises(ValueError, match="fill_seeds"):
        ResearchSettings.from_json(json.dumps(document | {"fill_seeds": 5}))
    with pytest.raises(ValueError):
        settings(fill_model="close")
    with pytest.raises(ValueError):
        settings(fill_model="uniform", fill_seeds=0)
