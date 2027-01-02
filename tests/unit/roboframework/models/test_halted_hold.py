"""짧은 정지의 하루살이 매매 막기(Portfolio.md 13.8): 새 후보는 정지한 보유를 두고 풀린 날 새로 정한다.

@doc: knowledge/semantic/design/Portfolio.md#138-정지한-보유-종목
"""

from datetime import datetime
from decimal import Decimal

import pytest

from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    BETA_FEATURE,
    DecisionReason,
    HeldWeights,
    LowBetaStrategy,
    LowVolatilityStrategy,
    Moving,
    Observation,
    PortfolioInputs,
    PortfolioStrategy,
    TradeCosts,
)
from roboframework.features import VOLATILITY_FEATURE


def _stock(name: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=name, asset_class=AssetClass.STOCK)


BETAS = {"A": 0.1, "B": 0.2, "C": 0.3, "D": 0.4, "E": 0.5}


def _inputs(
    as_of: datetime,
    names: list[str],
    held: dict[str, str],
    *,
    halted: tuple[str, ...] = (),
    moving: dict[str, Moving] | None = None,
) -> PortfolioInputs:
    weights = {_stock(name): Decimal(value) for name, value in held.items()}
    return PortfolioInputs(
        observation=Observation(
            as_of=as_of,
            features={
                _stock(name): {BETA_FEATURE: BETAS[name], VOLATILITY_FEATURE: BETAS[name] / 10} for name in names
            },
        ),
        forecast=None,
        is_calibrated=True,
        holdings=HeldWeights(weights=weights, cash=1 - sum(weights.values(), Decimal(0))),
        costs=TradeCosts(buy=0.00015, sell=0.00215),
        horizon_days=5,
        moving={_stock(name): mark for name, mark in (moving or {}).items()},
        halted=frozenset(_stock(name) for name in halted),
    )


class TestHoldHalted:
    """정지한 날은 두고 자리를 차지하며, 풀린 날 새로 정해 하루살이 매매가 없다. 지금 전략은 그대로다.

    @doc: knowledge/semantic/design/Portfolio.md#138-정지한-보유-종목
    """

    def test_halted_is_kept_and_takes_a_slot(self, as_of: datetime) -> None:
        strategy = LowBetaStrategy(slots=2, horizon_days=5)
        # A가 정지해 통계량이 없다. 앞날의 판다 표시도 지운다.
        decision = strategy.decide(
            _inputs(as_of, ["B", "C", "D"], {"A": "0.5"}, halted=("A",), moving={"A": Moving.SELLING})
        )
        assert decision.target.weights == {_stock("A"): Decimal("0.5"), _stock("B"): Decimal("0.5")}
        assert decision.reasons[_stock("A")] is DecisionReason.KEEP
        assert _stock("A") in decision.kept
        assert _stock("A") not in decision.moving

    def test_no_round_trip_after_the_halt(self, as_of: datetime) -> None:
        strategy = LowBetaStrategy(slots=2, horizon_days=5)
        halted_day = strategy.decide(_inputs(as_of, ["B", "C"], {"A": "0.5", "B": "0.5"}, halted=("A",)))
        # 풀린 날: A가 다시 순위에 들어 그대로 들고, 팔지 않는다.
        held = {item.symbol: str(weight) for item, weight in halted_day.target.weights.items()}
        moving = {item.symbol: mark for item, mark in halted_day.moving.items()}
        resumed = strategy.decide(_inputs(as_of, ["A", "B", "C"], held, moving=moving))
        assert resumed.target.weights == {_stock("A"): Decimal("0.5"), _stock("B"): Decimal("0.5")}
        assert all(reason is DecisionReason.KEEP for reason in resumed.reasons.values())

    def test_old_rule_sells_and_current_strategies_are_unchanged(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, ["B", "C"], {"A": "0.5"}, halted=("A",))
        without = _inputs(as_of, ["B", "C"], {"A": "0.5"})
        current: PortfolioStrategy = LowVolatilityStrategy(slots=2, horizon_days=5)
        assert current.decide(inputs) == current.decide(without)
        assert current.decide(inputs).reasons[_stock("A")] is DecisionReason.SELL
        # 새 후보도 halted가 비면 지금과 같은 규칙이다.
        assert LowBetaStrategy(slots=2, horizon_days=5).decide(without).reasons[_stock("A")] is DecisionReason.SELL

    def test_cash_and_sum(self, as_of: datetime) -> None:
        decision = LowBetaStrategy(slots=3, horizon_days=5).decide(
            _inputs(as_of, ["B", "C", "D"], {"A": "0.3"}, halted=("A",))
        )
        target = decision.target
        assert sum(target.weights.values(), target.cash[Currency.KRW]) == 1
        assert target.weights[_stock("A")] == Decimal("0.3")
        assert len(target.weights) == 3

    def test_bad_halted(self, as_of: datetime) -> None:
        with pytest.raises(TypeError):
            PortfolioInputs(
                observation=Observation(as_of=as_of, features={_stock("A"): {BETA_FEATURE: 0.1}}),
                forecast=None,
                is_calibrated=True,
                holdings=HeldWeights(weights={}, cash=Decimal(1)),
                costs=TradeCosts(buy=0.0, sell=0.0),
                horizon_days=5,
                halted={_stock("A")},  # type: ignore[arg-type]
            )
