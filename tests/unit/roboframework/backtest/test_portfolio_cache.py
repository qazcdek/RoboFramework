"""모의 계좌의 평가 캐시: 상태가 바뀌면 비우고, 문맥마다 캐시가 없을 때와 같은 값을 준다.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from datetime import UTC, datetime
from decimal import Decimal, localcontext
from fractions import Fraction

from roboframework.allocation import RateCostModel
from roboframework.backtest.market_data import DailyQuote
from roboframework.backtest.price_limits import LockedInstruments
from roboframework.backtest.runner import _Portfolio
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights

X = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
Y = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
COSTS = RateCostModel(
    buy_fee_rate=Decimal("0.00015"), sell_fee_rate=Decimal("0.00015"), sell_tax_rate=Decimal("0.002")
)


def _fresh(portfolio: _Portfolio) -> tuple[Decimal, dict]:
    """캐시를 쓰지 않고 지금 문맥에서 센 총자산과 비중."""
    equity = portfolio.cash + sum(
        (quantity * portfolio.mark_of(i) for i, quantity in portfolio.holdings.items()), Decimal(0)
    )
    return equity, {i: q * portfolio.mark_of(i) / equity for i, q in portfolio.holdings.items()}


def _same(portfolio: _Portfolio) -> None:
    for precision in (28, 60):
        with localcontext(prec=precision):
            equity, weights = _fresh(portfolio)
            assert portfolio.equity().as_tuple() == equity.as_tuple()
            assert {i: w.as_tuple() for i, w in portfolio.weights().items()} == {
                i: w.as_tuple() for i, w in weights.items()
            }


def test_cache_follows_every_change() -> None:
    """매매, 배율, 가격 표시, 현금, 사전을 통째로 바꿈 뒤에 다시 센 값과 같다.

    @doc: knowledge/semantic/design/Backtest.md#8-계산-정밀도
    """
    portfolio = _Portfolio(Decimal("1000000.123456789"), COSTS, Decimal("0.005"))
    _same(portfolio)
    opens = {X: Decimal("333.3"), Y: Decimal("777.7")}
    target = TargetWeights(
        as_of=datetime(2025, 1, 2, tzinfo=UTC),
        weights={X: Decimal("0.4"), Y: Decimal("0.35")},
        cash={Currency.KRW: Decimal("0.25")},
    )
    portfolio.rebalance(target, opens, LockedInstruments(up=frozenset(), down=frozenset()))
    assert portfolio.holdings
    _same(portfolio)
    # 같은 상태에서는 다시 세지 않고, 문맥마다 따로 둔다.
    with localcontext(prec=60):
        first = portfolio.equity()
    assert portfolio.equity() is portfolio.equity()
    with localcontext(prec=60):
        assert portfolio.equity() is first
    portfolio.mark({X: Decimal("341.1"), Y: Decimal("770.3")})
    _same(portfolio)
    portfolio.apply_share_factors({X: DailyQuote(bar=None, share_factor=Fraction(3, 2))})
    _same(portfolio)
    portfolio.cash += Decimal("0.5")
    _same(portfolio)
    portfolio.holdings = {X: 7}
    portfolio._marks = {X: Decimal("12.5")}
    _same(portfolio)
    weights = portfolio.weights()
    weights[X] = Decimal(0)
    assert portfolio.weights()[X] != 0
    portfolio.rebalance(
        TargetWeights(as_of=datetime(2025, 1, 3, tzinfo=UTC), weights={}, cash={Currency.KRW: Decimal(1)}),
        {X: Decimal("12.5")},
        LockedInstruments(up=frozenset(), down=frozenset()),
    )
    assert not portfolio.holdings
    _same(portfolio)
