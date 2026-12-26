"""짧은 정지를 끝까지 돌린다: 새 후보는 풀린 날 팔고 다시 사지 않고, 앞 전략과 폐지 처리는 그대로다.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    BacktestResult,
    DailyQuote,
    PortfolioModelStrategy,
    PredictionTable,
    run_tranches,
)
from roboframework.features import risk_premium_name
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    CostAwareTopEqualStrategy,
    PortfolioStrategy,
    InverseVolatilityTopStrategy,
    TradeCosts,
)
from roboframework.models._portfolio_rules import Band

from .conftest import FakeMarketData, make_walk

H = 5
DAYS = 110
HALT = 40
STOCKS = [Instrument(market=Market.KR, symbol=f"{n:06d}", asset_class=AssetClass.STOCK) for n in range(6)]
A = STOCKS[0]


class _HoldingTop(CostAwareTopEqualStrategy):
    """새 후보와 같은 규칙으로 정지한 보유를 두는 예측 상위 전략. 통계량이 필요 없어 정지만 본다."""

    def _band(self) -> Band:
        return replace(super()._band(), hold_halted=True)


class _Rows(FakeMarketData):
    """`gone`번째 날부터 A의 행이 없는 시세."""

    def __init__(self, prices: dict, factors: dict | None = None, gone: int | None = None) -> None:
        super().__init__(prices, factors)
        self.gone = gone

    def quotes(self, day: date) -> dict[Instrument, DailyQuote]:
        found = super().quotes(day)
        if self.gone is not None and self.days.index(day) >= self.gone:
            del found[A]
        return found


def _market(halt: int, *, factor: Fraction | None = None, gone: bool = False) -> _Rows:
    """A가 HALT번째 날부터 halt일 거래되지 않는 시세. factor를 주면 정지 가운데에 액면분할이 있다."""
    before, after = 10_000, 10_000 if factor is None else int(10_000 / factor)
    series = [(before, before)] * HALT + [None] * halt + [(after, after)] * (DAYS - HALT - halt)
    prices = {item: [(10_000, 10_000)] * DAYS for item in STOCKS} | {A: series}
    factors = {} if factor is None else {(A, HALT + halt // 2): factor}
    return _Rows(prices, factors, gone=HALT + halt if gone else None)


def _table(data: _Rows) -> PredictionTable:
    """A의 예측이 늘 가장 높다. 거래가 없던 날에는 종목군에서 빠져 예측이 없다."""
    days = {}
    for day in data.days:
        quotes = data.quotes(day)
        days[day] = {
            item: 0.02 - 0.004 * number
            for number, item in enumerate(STOCKS)
            if item in quotes and quotes[item].bar is not None
        }
    return PredictionTable(prediction_name=risk_premium_name(H), days=days)


def _run(data: _Rows, strategy: PortfolioStrategy, *, tranches: int, start: int = 10) -> BacktestResult:
    """몫 하나면 날마다, 다섯이면 5거래일마다 하루씩 어긋나게 고른다."""
    table = _table(data)
    offsets = range(tranches)
    return run_tranches(
        data=data,
        strategies=[
            PortfolioModelStrategy(
                predictions=table,
                strategy=strategy,
                costs=TradeCosts(buy=0.0, sell=0.0),
                is_calibrated=True,
                horizon_days=H,
                rebalance_days=tranches,
                offset=offset,
            )
            for offset in offsets
        ],
        start=data.days[start],
        end=data.days[-1],
        initial_cash=Decimal(1_000_000_000),
        cost_model=ZeroCostModel(),
    )


def _own_trades(result: BacktestResult) -> dict[date, int]:
    """날마다 A를 산(양수) 주식 수나 판(음수) 주식 수."""
    found = {}
    for day, trades in result.trades.items():
        if A in trades:
            found[day] = trades[A]
    return found


@pytest.mark.parametrize("tranches", [1, 5])
@pytest.mark.parametrize("halt", [5, 19, 45])
class TestShortHalt:
    """5, 19, 45거래일의 정지를 몫 하나 날마다와 몫 다섯의 겹친 일정으로 돌린다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """

    def test_the_new_candidate_does_not_sell_and_buy_back(self, halt: int, tranches: int) -> None:
        data = _market(halt)
        result = _run(data, _HoldingTop(slots=3, horizon_days=H), tranches=tranches)
        trades = _own_trades(result)
        assert trades, "A는 정지 앞에 산다"
        resumed = data.days[HALT + halt]
        assert not [day for day, amount in trades.items() if day >= resumed and amount < 0]
        halted = set(data.days[HALT : HALT + halt])
        assert not halted & set(trades)
        assert not result.delisted

    def test_the_old_rule_still_sells_on_the_first_day(self, halt: int, tranches: int) -> None:
        data = _market(halt)
        result = _run(data, CostAwareTopEqualStrategy(slots=3, horizon_days=H), tranches=tranches)
        trades = _own_trades(result)
        # 앞 전략은 halted를 쓰지 않아 정지한 동안 판다고 정하고 풀린 뒤 다시 산다(앞과 같은 동작).
        assert trades[data.days[HALT + halt]] < 0
        assert any(amount > 0 for day, amount in trades.items() if day > data.days[HALT + halt])

    def test_a_split_during_the_halt_is_not_a_trade(self, halt: int, tranches: int) -> None:
        plain = _run(_market(halt), _HoldingTop(slots=3, horizon_days=H), tranches=tranches)
        data = _market(halt, factor=Fraction(5))
        split = _run(data, _HoldingTop(slots=3, horizon_days=H), tranches=tranches)
        assert [record.equity for record in split.records] == [record.equity for record in plain.records]
        resumed = data.days[HALT + halt]
        assert not [day for day, amount in _own_trades(split).items() if day >= resumed and amount < 0]

    def test_delisting_after_the_halt_is_as_before(self, halt: int, tranches: int) -> None:
        data = _market(halt, gone=True)
        new = _run(data, _HoldingTop(slots=3, horizon_days=H), tranches=tranches)
        # 행이 사라진 다음 거래일이 아니라 사라진 날에 현금이 되고, 다시 들지 않는다.
        assert {item.day for item in new.delisted} == {data.days[HALT + halt]}
        assert {item.is_zeroed for item in new.delisted} == {halt >= 40}
        assert sum(item.quantity for item in new.delisted) > 0
        assert all(A not in record.weights for record in new.records if record.day >= data.days[HALT + halt])


@pytest.mark.parametrize("tranches", [1, 5])
@pytest.mark.parametrize("halt", [5, 19, 45])
def test_a_real_candidate_does_not_trade_for_a_day(halt: int, tranches: int) -> None:
    """실제 새 후보(예측 상위의 역변동성)도 같다: 흔들리는 시세에서 풀린 날 팔고 곧 다시 사지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#57-portfoliomodelstrategy
    """
    days, first = 200, 120
    prices = dict(zip(STOCKS, make_walk(len(STOCKS), days).values(), strict=True))
    prices[A] = [None if first <= n < first + halt else value for n, value in enumerate(prices[A])]
    data = _Rows(prices)
    arguments = {"tranches": tranches, "start": 80}
    result = _run(data, InverseVolatilityTopStrategy(slots=3, cap=Decimal("0.5"), horizon_days=H), **arguments)
    trades = _own_trades(result)
    assert trades and min(trades) < data.days[first]
    # 풀린 날에는 매매가 없다. 그 뒤에 값이 바뀌어 줄이거나 내보내도 다시 사지 않는다.
    assert data.days[first + halt] not in trades
    assert not [day for day, amount in trades.items() if day > data.days[first] and amount > 0]
