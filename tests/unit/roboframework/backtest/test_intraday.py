"""분봉 단타 하루 실행 뼈대 단위 시험.

@doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
"""

from datetime import datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from roboframework.allocation import RateCostModel, ZeroCostModel
from roboframework.backtest.intraday import (
    KR_REGULAR_SESSION,
    US_REGULAR_SESSION,
    IntradaySession,
    simulate_intraday_day,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market

KST = ZoneInfo("Asia/Seoul")
STOCK = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
FEE = RateCostModel(
    buy_fee_rate=Decimal("0.00015"),
    sell_fee_rate=Decimal("0.00015"),
    sell_tax_rate=Decimal("0.002"),
)


def _bar(hour: int, minute: int, o: int, h: int, l: int, c: int, *, inst: Instrument = STOCK) -> Bar:
    return Bar(
        instrument=inst,
        interval=BarInterval.MINUTE_1,
        start=datetime(2027, 1, 4, hour, minute, tzinfo=KST),
        open=Decimal(o),
        high=Decimal(h),
        low=Decimal(l),
        close=Decimal(c),
        volume=Decimal(1000),
    )


def test_session_filters_after_market_bars_and_validates_order() -> None:
    """정규장 봉만 남기고 애프터마켓(16:00~)을 제외한다.

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """
    pre = _bar(8, 59, 100, 100, 100, 100)
    reg = _bar(9, 0, 100, 100, 100, 100)
    after = _bar(16, 1, 100, 100, 100, 100)
    assert not KR_REGULAR_SESSION.is_regular_bar(pre)
    assert KR_REGULAR_SESSION.is_regular_bar(reg)
    assert not KR_REGULAR_SESSION.is_regular_bar(after)
    assert US_REGULAR_SESSION.market is Market.US
    with pytest.raises(ValueError):
        IntradaySession(
            market=Market.KR,
            regular_open=KR_REGULAR_SESSION.regular_open,
            regular_close=KR_REGULAR_SESSION.regular_close,
            entry_cutoff=KR_REGULAR_SESSION.force_flat_at,
            force_flat_at=KR_REGULAR_SESSION.entry_cutoff,
        )


def test_next_bar_open_entry_and_forced_eod_flatten_with_costs() -> None:
    """신호 봉 다음 봉 시가로 진입하고 `force_flat_at`에 강제 청산하며 비용을 뺀다.

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """
    bars = [
        _bar(9, 10, 10_000, 10_100, 9_900, 10_050),  # 진입 신호 봉
        _bar(9, 11, 10_200, 10_300, 10_150, 10_250),  # 다음 봉 시가 10,200 진입
        _bar(15, 20, 10_500, 10_600, 10_400, 10_550),  # 강제 청산 시가 10,500
        _bar(16, 30, 12_000, 12_000, 12_000, 12_000),  # 애프터마켓 무시
    ]
    trades = simulate_intraday_day(
        session=KR_REGULAR_SESSION,
        bars=bars,
        entry_times={bars[0].start},
        cost_model=FEE,
        capital=Decimal(100_000),
    )
    assert len(trades) == 1
    t = trades[0]
    assert t.entry_time == bars[1].start and t.entry_price == Decimal(10_200)
    assert t.exit_time == bars[2].start and t.exit_price == Decimal(10_500)
    assert t.exit_reason == "eod_flat"
    assert t.quantity == 9
    assert t.gross_pnl == Decimal(2_700)
    assert t.cost > 0 and t.net_pnl == t.gross_pnl - t.cost


def test_stop_loss_wins_over_take_profit_in_same_bar() -> None:
    """같은 1분봉에서 손절·익절이 함께 닿으면 손절을 먼저 적용한다.

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """
    bars = [
        _bar(9, 10, 10_000, 10_000, 10_000, 10_000),
        _bar(9, 11, 10_000, 10_000, 10_000, 10_000),
        _bar(9, 12, 10_000, 11_000, 9_500, 10_500),  # +10%와 -5% 둘 다 터치
    ]
    trades = simulate_intraday_day(
        session=KR_REGULAR_SESSION,
        bars=bars,
        entry_times={bars[0].start},
        stop_loss_rate=Decimal("0.02"),
        take_profit_rate=Decimal("0.05"),
        cost_model=ZeroCostModel(),
        capital=Decimal(100_000),
    )
    assert len(trades) == 1
    assert trades[0].exit_reason == "stop_loss"
    assert trades[0].exit_price == Decimal(9_800)


def test_entry_cutoff_blocks_late_entries() -> None:
    """진입 마감 시각 이후의 신호는 진입하지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """
    bars = [
        _bar(15, 0, 10_000, 10_000, 10_000, 10_000),
        _bar(15, 1, 10_000, 10_000, 10_000, 10_000),
        _bar(15, 20, 10_000, 10_000, 10_000, 10_000),
    ]
    trades = simulate_intraday_day(
        session=KR_REGULAR_SESSION,
        bars=bars,
        entry_times={bars[0].start},
        cost_model=ZeroCostModel(),
        capital=Decimal(100_000),
    )
    assert trades == ()


def test_force_flat_bar_exits_at_open_before_checking_stop_or_take() -> None:
    """강제 청산 봉에서는 그 봉의 고가·저가(손절·익절)를 보지 않고 시가로 청산한다.

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """
    bars = [
        _bar(9, 10, 10_000, 10_000, 10_000, 10_000),
        _bar(9, 11, 10_000, 10_000, 10_000, 10_000),
        _bar(15, 20, 10_000, 12_000, 8_000, 10_500),  # 15:20 강제 청산 시가 10,000 우선
    ]
    trades = simulate_intraday_day(
        session=KR_REGULAR_SESSION,
        bars=bars,
        entry_times={bars[0].start},
        stop_loss_rate=Decimal("0.05"),
        take_profit_rate=Decimal("0.05"),
        cost_model=ZeroCostModel(),
        capital=Decimal(100_000),
    )
    assert len(trades) == 1
    assert trades[0].exit_reason == "eod_flat"
    assert trades[0].exit_price == Decimal(10_000)
