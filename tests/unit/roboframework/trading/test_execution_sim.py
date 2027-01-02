"""구현 부족분과 지정가 사후 시뮬레이션 단위 시험.

@doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
"""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from roboframework.broker import OrderSide
from roboframework.storage.realtime import BookSnapshot, TradeTick
from roboframework.trading.execution_sim import (
    shortfall_bps,
    simulate_limit_order,
    simulate_market_order,
    summarize_order_book,
    total_shortfall_bps,
)

_SEOUL = ZoneInfo("Asia/Seoul")
_AT = datetime(2026, 12, 30, 9, 1, tzinfo=_SEOUL)


def _book(
    asks: list[tuple[int, int]] | None = None,
    bids: list[tuple[int, int]] | None = None,
) -> BookSnapshot:
    default_asks = [(10_010 + 10 * i, 50) for i in range(10)]
    default_bids = [(10_000 - 10 * i, 40) for i in range(10)]
    a = tuple((Decimal(p), Decimal(q)) for p, q in (asks if asks is not None else default_asks))
    b = tuple((Decimal(p), Decimal(q)) for p, q in (bids if bids is not None else default_bids))
    return BookSnapshot(
        symbol="005930",
        at=_AT,
        received_at=_AT,
        hour_class="0",
        asks=a,
        bids=b,
        total_ask_quantity=sum((q for _, q in a), Decimal(0)),
        total_bid_quantity=sum((q for _, q in b), Decimal(0)),
    )


def _tick(price: int, volume: int) -> TradeTick:
    return TradeTick(
        symbol="005930",
        at=_AT,
        received_at=_AT,
        price=Decimal(price),
        change=Decimal(0),
        volume=Decimal(volume),
        cumulative_volume=Decimal(volume),
        best_ask=Decimal(10_010),
        best_bid=Decimal(10_000),
        side="2",
    )


def test_shortfall_bps_signs_and_total_with_unfilled_opportunity_cost() -> None:
    """매수·매도 방향에 맞춰 양수가 불리, 음수가 유리이고 미체결 기회비용을 수량 가중 합산한다.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    assert shortfall_bps(OrderSide.BUY, Decimal(10_050), Decimal(10_000)) == pytest.approx(50.0)
    assert shortfall_bps(OrderSide.BUY, Decimal(9_950), Decimal(10_000)) == pytest.approx(-50.0)
    assert shortfall_bps(OrderSide.SELL, Decimal(9_950), Decimal(10_000)) == pytest.approx(50.0)
    assert shortfall_bps(OrderSide.SELL, Decimal(10_050), Decimal(10_000)) == pytest.approx(-50.0)

    # 100주 중 60주는 기준가보다 10bp 유리(-10bp), 40주는 놓쳐서 대체가 +100bp -> 0.6*(-10)+0.4*(100) = +34bp
    total = total_shortfall_bps(
        OrderSide.BUY,
        ordered_quantity=100,
        filled_quantity=60,
        average_price=Decimal(9_990),
        reference_price=Decimal(10_000),
        fallback_price=Decimal(10_100),
    )
    assert total == pytest.approx(34.0)

    with pytest.raises(ValueError):
        shortfall_bps(OrderSide.BUY, Decimal(0), Decimal(10_000))
    with pytest.raises(ValueError):
        total_shortfall_bps(
            OrderSide.BUY,
            ordered_quantity=10,
            filled_quantity=5,
            average_price=None,
            reference_price=Decimal(10_000),
            fallback_price=Decimal(10_100),
        )


def test_summarize_order_book_and_market_order_walk() -> None:
    """스프레드·잔량 불균형과 10단계 호가 소진 평균가를 정확히 계산한다.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    book = _book()
    metrics = summarize_order_book(book)
    assert metrics.best_bid == Decimal(10_000)
    assert metrics.best_ask == Decimal(10_010)
    assert metrics.mid_price == Decimal(10_005)
    assert metrics.spread_bps == pytest.approx(float(Decimal(10) / Decimal(10_005) * Decimal(10_000)))
    assert metrics.imbalance_l1 == pytest.approx((40 - 50) / 90)
    assert metrics.imbalance_total == pytest.approx((400 - 500) / 900)

    # 80주 매수 -> 1단계 50주 @ 10010 + 2단계 30주 @ 10020
    sim = simulate_market_order(OrderSide.BUY, 80, book)
    assert sim.filled_quantity == 80
    assert sim.unfilled_quantity == 0
    assert sim.levels_used == 2
    expected_avg = Decimal(50 * 10_010 + 30 * 10_020) / Decimal(80)
    assert sim.average_price == expected_avg
    assert sim.realized_shortfall_bps is not None and sim.realized_shortfall_bps > 0
    assert sim.total_shortfall_bps == sim.realized_shortfall_bps


def test_limit_order_strict_through_vs_touch_and_timeout_fallback() -> None:
    """기본은 지정가 관통 체결만 인정하고, 타임아웃 시 남은 수량을 반대 호가로 넘긴다.

    @doc: knowledge/semantic/design/EngineTrading.md#913-구현-부족분과-지정가-사후-시뮬레이션
    """
    ticks = [_tick(10_000, 30), _tick(9_990, 40)]
    strict = simulate_limit_order(
        OrderSide.BUY,
        60,
        limit_price=Decimal(10_000),
        reference_price=Decimal(10_005),
        trades=ticks,
        fallback_price=Decimal(10_100),
    )
    assert strict.filled_quantity == 40
    assert strict.unfilled_quantity == 20
    assert strict.average_price == Decimal(10_000)
    assert strict.realized_shortfall_bps == pytest.approx(shortfall_bps(OrderSide.BUY, Decimal(10_000), Decimal(10_005)))

    touch = simulate_limit_order(
        OrderSide.BUY,
        60,
        limit_price=Decimal(10_000),
        reference_price=Decimal(10_005),
        trades=ticks,
        include_touch=True,
    )
    assert touch.filled_quantity == 60
    assert touch.unfilled_quantity == 0

    crossed = simulate_limit_order(
        OrderSide.BUY,
        60,
        limit_price=Decimal(10_000),
        reference_price=Decimal(10_005),
        trades=ticks,
        timeout_fallback_book=_book(),
    )
    assert crossed.filled_quantity == 60
    assert crossed.unfilled_quantity == 0
    assert crossed.levels_used == 1
    assert crossed.average_price == Decimal(40 * 10_000 + 20 * 10_010) / Decimal(60)
