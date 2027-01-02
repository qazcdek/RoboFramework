"""위험 관리 판정의 단위 테스트.

@doc: knowledge/semantic/design/EngineRisk.md#4-계좌-상태와-판정
"""

from dataclasses import replace
from datetime import date
from decimal import Decimal

import pytest

from roboframework.broker import OrderRequest, OrderSide, OrderType
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.risk import (
    AccountState,
    RejectReason,
    RiskDecision,
    RiskLimits,
    reject_all,
    review_orders,
)

SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
HYNIX = Instrument(market=Market.KR, symbol="000660", asset_class=AssetClass.STOCK)
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
PRICE = Decimal(10_000)
# 경계를 셈하기 쉬운 한도. 평가액 1,000만 원 계좌다.
LIMITS = RiskLimits(
    max_daily_loss=Decimal("0.03"),
    max_total_loss=Decimal("0.15"),
    max_order_value=Decimal(1_000_000),
    max_daily_order_value=Decimal(3_000_000),
    max_position_weight=Decimal("0.20"),
    max_daily_order_count=5,
    max_price_deviation=Decimal("0.05"),
)


def _state(**changes: object) -> AccountState:
    values: dict[str, object] = {
        "cash": Decimal(5_000_000),
        "equity": Decimal(10_000_000),
        "day_start_equity": Decimal(10_000_000),
        "baseline_equity": Decimal(10_000_000),
        "holdings": {SAMSUNG: Decimal(50)},
        "last_prices": {SAMSUNG: PRICE, HYNIX: PRICE, APPLE: Decimal(200)},
    }
    values.update(changes)
    return AccountState(**values)  # type: ignore[arg-type]


_counter = iter(range(1_000_000))


def _order(
    quantity: int,
    *,
    side: OrderSide = OrderSide.BUY,
    instrument: Instrument = HYNIX,
    limit: Decimal | None = None,
) -> OrderRequest:
    return OrderRequest(
        instrument=instrument,
        side=side,
        quantity=Decimal(quantity),
        order_type=OrderType.MARKET if limit is None else OrderType.LIMIT,
        limit_price=limit,
        client_order_id=f"o{next(_counter)}",
    )


def _reasons(decision: RiskDecision) -> set[RejectReason]:
    return {rejection.reason for rejection in decision.rejections}


def _one(order: OrderRequest, state: AccountState | None = None, limits: RiskLimits = LIMITS):
    (decision,) = review_orders(limits, state or _state(), [order], halted=False)
    return decision


def test_plain_order_passes() -> None:
    """한도 안의 주문은 통과하고 받은 순서대로 돌려준다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    orders = [_order(10), _order(5, side=OrderSide.SELL, instrument=SAMSUNG)]

    decisions = review_orders(LIMITS, _state(), orders, halted=False)

    assert [decision.request for decision in decisions] == orders
    assert all(decision.approved for decision in decisions)


def test_order_value_boundary() -> None:
    """주문 금액이 한도와 같으면 통과, 넘으면 거부. 매도에도 적용한다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    limits = replace(LIMITS, max_position_weight=Decimal(1))
    assert _one(_order(100), limits=limits).approved
    assert _reasons(_one(_order(101), limits=limits)) == {RejectReason.ORDER_VALUE}
    state = _state(holdings={SAMSUNG: Decimal(500)})
    sell = _order(101, side=OrderSide.SELL, instrument=SAMSUNG)
    assert _reasons(_one(sell, state)) == {RejectReason.ORDER_VALUE}


def test_order_value_uses_limit_price_and_multiplier() -> None:
    """지정가 주문은 지정가로, 승수를 곱해 금액을 센다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    limits = replace(LIMITS, max_position_weight=Decimal(1))
    assert _one(_order(95, limit=Decimal(10_500)), limits=limits).approved
    assert _reasons(_one(_order(96, limit=Decimal(10_500)), limits=limits)) == {
        RejectReason.ORDER_VALUE
    }
    future = Instrument(
        market=Market.KR,
        symbol="101W3000",
        asset_class=AssetClass.FUTURE,
        underlying="KOSPI200",
        expiry=date(2027, 3, 11),
        multiplier=Decimal(10),
    )
    state = _state(last_prices={future: PRICE})
    assert _one(_order(10, instrument=future), state, limits).approved
    assert _reasons(_one(_order(11, instrument=future), state, limits)) == {
        RejectReason.ORDER_VALUE
    }


def test_daily_order_value_boundary() -> None:
    """오늘 낸 금액과 앞서 통과한 금액을 더해 한도와 같으면 통과, 넘으면 거부.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    state = _state(ordered_value_today=Decimal(2_000_000))
    first, second = review_orders(
        LIMITS, state, [_order(50), _order(50, instrument=SAMSUNG)], halted=False
    )
    assert first.approved
    assert second.approved
    third = review_orders(LIMITS, state, [_order(50), _order(50), _order(1)], halted=False)
    assert [d.approved for d in third] == [True, True, False]
    assert _reasons(third[2]) == {RejectReason.DAILY_ORDER_VALUE}


def test_daily_order_count_boundary() -> None:
    """오늘 낸 수 + 앞서 통과한 수 + 1이 한도와 같으면 통과, 넘으면 거부.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    state = _state(order_count_today=3)
    decisions = review_orders(LIMITS, state, [_order(1), _order(1), _order(1)], halted=False)

    assert [d.approved for d in decisions] == [True, True, False]
    assert _reasons(decisions[2]) == {RejectReason.DAILY_ORDER_COUNT}


def test_rejected_order_is_not_counted() -> None:
    """거부한 주문은 뒤 주문의 하루 금액·수에 넣지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    state = _state(order_count_today=4)
    decisions = review_orders(LIMITS, state, [_order(101), _order(1)], halted=False)

    assert [d.approved for d in decisions] == [False, True]


def test_daily_loss_boundary_blocks_buys_only() -> None:
    """하루 손실이 한도에 닿으면 매수를 거부하고, 매도는 통과한다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    under = _state(equity=Decimal(9_700_001), baseline_equity=Decimal(9_000_000))
    at = _state(equity=Decimal(9_700_000), baseline_equity=Decimal(9_000_000))
    assert _one(_order(1), under).approved
    assert _reasons(_one(_order(1), at)) == {RejectReason.DAILY_LOSS}
    assert _one(_order(1, side=OrderSide.SELL, instrument=SAMSUNG), at).approved


def test_total_loss_boundary_blocks_buys_only() -> None:
    """누적 손실이 한도에 닿으면 매수를 거부하고, 매도는 통과한다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    under = _state(equity=Decimal(8_500_001), day_start_equity=Decimal(8_500_001))
    at = _state(equity=Decimal(8_500_000), day_start_equity=Decimal(8_500_000))
    assert _one(_order(1), under).approved
    assert _reasons(_one(_order(1), at)) == {RejectReason.TOTAL_LOSS}
    assert _one(_order(1, side=OrderSide.SELL, instrument=SAMSUNG), at).approved


def test_position_weight_boundary() -> None:
    """체결 뒤 비중이 한도와 같으면 통과, 넘으면 거부. 보유와 앞서 통과한 매수를 더한다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    limits = replace(LIMITS, max_order_value=Decimal(5_000_000))
    assert _one(_order(200), limits=limits).approved
    assert _one(_order(150, instrument=SAMSUNG), limits=limits).approved
    assert _reasons(_one(_order(151, instrument=SAMSUNG), limits=limits)) == {
        RejectReason.POSITION_WEIGHT
    }
    decisions = review_orders(limits, _state(), [_order(200), _order(1)], halted=False)
    assert [d.approved for d in decisions] == [True, False]
    assert _reasons(decisions[1]) == {RejectReason.POSITION_WEIGHT}
    heavy = _state(holdings={SAMSUNG: Decimal(500)})
    assert _one(_order(1, side=OrderSide.SELL, instrument=SAMSUNG), heavy).approved


def test_zero_equity_rejects_buys() -> None:
    """평가액이 0이면 비중을 셀 수 없어 매수를 거부한다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    state = _state(equity=Decimal(0), holdings={})

    assert RejectReason.POSITION_WEIGHT in _reasons(_one(_order(1), state))


def test_price_deviation_boundary() -> None:
    """지정가가 최근가에서 한도만큼 벗어나면 통과, 넘으면 거부. 위아래, 매수·매도 모두.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    assert _one(_order(1, limit=Decimal(10_500))).approved
    assert _one(_order(1, limit=Decimal(9_500))).approved
    assert _reasons(_one(_order(1, limit=Decimal(10_501)))) == {RejectReason.PRICE_DEVIATION}
    sell = _order(1, side=OrderSide.SELL, instrument=SAMSUNG, limit=Decimal(9_499))
    assert _reasons(_one(sell)) == {RejectReason.PRICE_DEVIATION}
    assert _one(_order(1)).approved


def test_cash_uses_earlier_sells_and_buys() -> None:
    """현금을 넘는 매수는 거부한다. 앞서 통과한 매도는 더하고 매수는 뺀다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    limits = replace(LIMITS, max_position_weight=Decimal(1))
    state = _state(cash=Decimal(1_000_000), holdings={SAMSUNG: Decimal(100)})
    assert _one(_order(100), state, limits).approved
    assert _reasons(_one(_order(100), _state(cash=Decimal(999_999)), limits)) == {
        RejectReason.INSUFFICIENT_CASH
    }
    poor = _state(cash=Decimal(0), holdings={SAMSUNG: Decimal(100)})
    sell = _order(50, side=OrderSide.SELL, instrument=SAMSUNG)
    decisions = review_orders(limits, poor, [sell, _order(50), _order(1)], halted=False)
    assert [d.approved for d in decisions] == [True, True, False]
    assert _reasons(decisions[2]) == {RejectReason.INSUFFICIENT_CASH}


def test_oversell() -> None:
    """보유보다 많은 매도는 거부한다. 앞서 통과한 매도를 뺀다.

    @doc: knowledge/semantic/design/EngineRisk.md#32-한도
    """
    sell = OrderSide.SELL
    assert _one(_order(50, side=sell, instrument=SAMSUNG)).approved
    assert _reasons(_one(_order(51, side=sell, instrument=SAMSUNG))) == {RejectReason.OVERSELL}
    assert _reasons(_one(_order(1, side=sell))) == {RejectReason.OVERSELL}
    decisions = review_orders(
        LIMITS,
        _state(),
        [_order(30, side=sell, instrument=SAMSUNG), _order(30, side=sell, instrument=SAMSUNG)],
        halted=False,
    )
    assert [d.approved for d in decisions] == [True, False]


def test_currency_and_missing_price() -> None:
    """통화가 다르거나 최근가가 없으면 거부하고 금액 한도는 보지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    assert _reasons(_one(_order(1, instrument=APPLE))) == {RejectReason.CURRENCY}
    no_price = _state(last_prices={})
    assert _reasons(_one(_order(1_000_000), no_price)) == {RejectReason.NO_PRICE}
    both = _state(last_prices={})
    assert _reasons(_one(_order(1, instrument=APPLE), both)) == {
        RejectReason.CURRENCY,
        RejectReason.NO_PRICE,
    }


def test_collects_every_reason() -> None:
    """걸린 이유를 모두 담고, 설명에 값과 한도가 있다.

    @doc: knowledge/semantic/design/EngineRisk.md#42-판정-결과
    """
    state = _state(equity=Decimal(8_000_000), cash=Decimal(0), order_count_today=5)

    decision = _one(_order(400, limit=Decimal(20_000)), state)

    assert _reasons(decision) == {
        RejectReason.PRICE_DEVIATION,
        RejectReason.ORDER_VALUE,
        RejectReason.DAILY_ORDER_VALUE,
        RejectReason.DAILY_ORDER_COUNT,
        RejectReason.DAILY_LOSS,
        RejectReason.TOTAL_LOSS,
        RejectReason.POSITION_WEIGHT,
        RejectReason.INSUFFICIENT_CASH,
    }
    assert not decision.approved
    order_value = next(r for r in decision.rejections if r.reason is RejectReason.ORDER_VALUE)
    assert "8000000" in order_value.detail and "1000000" in order_value.detail


def test_halted_rejects_everything() -> None:
    """긴급 정지면 매도까지 모든 주문을 HALTED 하나로 거부한다.

    @doc: knowledge/semantic/design/EngineRisk.md#53-켜져-있을-때
    """
    orders = [_order(1), _order(1, side=OrderSide.SELL, instrument=SAMSUNG)]

    decisions = review_orders(LIMITS, _state(), orders, halted=True)

    assert [_reasons(d) for d in decisions] == [{RejectReason.HALTED}] * 2
    assert review_orders(LIMITS, _state(), orders, halted=False)[1].approved


def test_reject_all() -> None:
    """reject_all은 모든 주문을 한 이유로 거부한다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    decisions = reject_all([_order(1), _order(2)], RejectReason.BAD_SETTINGS, "broken")

    assert [(d.rejections[0].reason, d.rejections[0].detail) for d in decisions] == [
        (RejectReason.BAD_SETTINGS, "broken")
    ] * 2


@pytest.mark.parametrize(
    "field", ["cash", "equity", "day_start_equity", "baseline_equity", "ordered_value_today"]
)
def test_state_rejects_float(field: str) -> None:
    """계좌 상태의 금액이 float면 TypeError다.

    @doc: knowledge/semantic/design/EngineRisk.md#41-accountstate
    """
    with pytest.raises(TypeError):
        _state(**{field: 1000.0})


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"holdings": {SAMSUNG: 5.0}}, TypeError),
        ({"last_prices": {SAMSUNG: 10_000.0}}, TypeError),
        ({"holdings": {"005930": Decimal(1)}}, TypeError),
        ({"order_count_today": True}, TypeError),
        ({"currency": "KRW"}, TypeError),
        ({"equity": Decimal(-1)}, ValueError),
        ({"day_start_equity": Decimal(0)}, ValueError),
        ({"baseline_equity": Decimal(0)}, ValueError),
        ({"ordered_value_today": Decimal(-1)}, ValueError),
        ({"order_count_today": -1}, ValueError),
        ({"holdings": {SAMSUNG: Decimal(0)}}, ValueError),
        ({"last_prices": {SAMSUNG: Decimal(0)}}, ValueError),
    ],
)
def test_state_rejects_bad_values(changes: dict[str, object], error: type[Exception]) -> None:
    """타입이 틀리면 TypeError, 값이 틀리면 ValueError다.

    @doc: knowledge/semantic/design/EngineRisk.md#41-accountstate
    """
    with pytest.raises(error):
        _state(**changes)


def test_state_copies_mappings() -> None:
    """매핑은 읽기 전용 복사로 담는다. 음수 보유(매도 포지션)와 음수 현금은 받는다.

    @doc: knowledge/semantic/design/EngineRisk.md#41-accountstate
    """
    holdings = {SAMSUNG: Decimal(-5)}
    state = _state(holdings=holdings, cash=Decimal(-1))
    holdings[HYNIX] = Decimal(1)

    assert dict(state.holdings) == {SAMSUNG: Decimal(-5)}
    with pytest.raises(TypeError):
        state.holdings[HYNIX] = Decimal(1)  # type: ignore[index]


def test_review_rejects_bad_input() -> None:
    """잘못된 입력은 TypeError, 겹치는 주문 식별자는 ValueError다.

    @doc: knowledge/semantic/design/EngineRisk.md#43-review_orders
    """
    order = _order(1)
    with pytest.raises(TypeError):
        review_orders(LIMITS, _state(), ["order"], halted=False)  # type: ignore[list-item]
    with pytest.raises(TypeError):
        review_orders(LIMITS, _state(), [order], halted=1)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        review_orders(None, _state(), [order], halted=False)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        review_orders(LIMITS, None, [order], halted=False)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        review_orders(LIMITS, _state(), [order, order], halted=False)
    assert review_orders(LIMITS, _state(currency=Currency.KRW), [], halted=False) == ()
