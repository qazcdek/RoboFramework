"""분봉 단타 하루 실행 뼈대: 정규장 필터, 다음 봉 시가 진입, 손절 우선, 장 마감 강제 청산.

@doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
"""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, localcontext

from roboframework.allocation import CostModel, TradeSide
from roboframework.market import Bar, Instrument, Market, require_decimal

_PRECISION = 60
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True, kw_only=True)
class IntradaySession:
    """시장별 정규장 시간과 진입 마감·당일 강제 청산 시각.

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """

    market: Market
    regular_open: time
    regular_close: time
    entry_cutoff: time
    force_flat_at: time

    def __post_init__(self) -> None:
        if not isinstance(self.market, Market):
            raise TypeError(f"market must be Market, got {type(self.market).__name__}")
        if not (self.regular_open < self.entry_cutoff < self.force_flat_at <= self.regular_close):
            raise ValueError(
                "session times must satisfy regular_open < entry_cutoff < force_flat_at <= regular_close"
            )

    def is_regular_bar(self, bar: Bar) -> bool:
        """봉의 시작 시각이 정규장 범위 안인지 확인한다(프리·애프터마켓 제외).

        @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
        """
        if bar.instrument.market is not self.market:
            return False
        local_time = bar.start.astimezone(self.market.timezone).time()
        return self.regular_open <= local_time < self.regular_close


# @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
KR_REGULAR_SESSION = IntradaySession(
    market=Market.KR,
    regular_open=time(9, 0),
    regular_close=time(15, 30),
    entry_cutoff=time(15, 0),
    force_flat_at=time(15, 20),
)
# @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
US_REGULAR_SESSION = IntradaySession(
    market=Market.US,
    regular_open=time(9, 30),
    regular_close=time(16, 0),
    entry_cutoff=time(15, 30),
    force_flat_at=time(15, 50),
)


@dataclass(frozen=True, slots=True, kw_only=True)
class IntradayTrade:
    """당일 진입·청산이 끝난 분봉 단타 거래 한 건.

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """

    instrument: Instrument
    day: date
    entry_time: datetime
    entry_price: Decimal
    exit_time: datetime
    exit_price: Decimal
    quantity: int
    gross_pnl: Decimal
    cost: Decimal
    net_pnl: Decimal
    exit_reason: str


def simulate_intraday_day(
    *,
    session: IntradaySession,
    bars: Sequence[Bar],
    entry_times: Collection[datetime],
    exit_times: Collection[datetime] = frozenset(),
    stop_loss_rate: Decimal | None = None,
    take_profit_rate: Decimal | None = None,
    cost_model: CostModel,
    capital: Decimal,
) -> tuple[IntradayTrade, ...]:
    """한 종목 하루의 분봉 단타를 모의한다(미래 정보 차단, 손절 우선, 당일 강제 청산).

    @doc: knowledge/semantic/design/Backtest.md#11-분봉-단타-실행-뼈대
    """
    if not isinstance(session, IntradaySession):
        raise TypeError(f"session must be IntradaySession, got {type(session).__name__}")
    if not isinstance(cost_model, CostModel):
        raise TypeError(f"cost_model must be CostModel, got {type(cost_model).__name__}")
    if require_decimal(capital, "capital") <= 0:
        raise ValueError(f"capital must be positive, got {capital}")
    if stop_loss_rate is not None and not 0 < require_decimal(stop_loss_rate, "stop_loss_rate") < 1:
        raise ValueError("stop_loss_rate must be in (0, 1)")
    if take_profit_rate is not None and require_decimal(take_profit_rate, "take_profit_rate") <= 0:
        raise ValueError("take_profit_rate must be positive")

    regular = sorted((bar for bar in bars if session.is_regular_bar(bar)), key=lambda b: b.start)
    if not regular:
        return ()
    instrument = regular[0].instrument
    if any(bar.instrument != instrument for bar in regular):
        raise ValueError("all bars must belong to the same instrument")
    days = {bar.start.astimezone(session.market.timezone).date() for bar in regular}
    if len(days) != 1:
        raise ValueError("all regular bars must belong to the same trading day")
    day = next(iter(days))

    entries = set(entry_times)
    exits = set(exit_times)
    trades: list[IntradayTrade] = []

    with localcontext() as context:
        context.prec = _PRECISION
        pending_entry = False
        holding: tuple[datetime, Decimal, int, Decimal] | None = None

        for idx, bar in enumerate(regular):
            local_time = bar.start.astimezone(session.market.timezone).time()
            is_last = idx == len(regular) - 1

            # 봉 t 마감에서 난 신호는 봉 t+1 시가로만 진입한다(미래 정보 차단).
            if pending_entry and holding is None:
                pending_entry = False
                if local_time < session.entry_cutoff and not is_last:
                    qty = _affordable_qty(cost_model, instrument, bar.open, capital)
                    if qty > 0:
                        entry_cost = cost_model.estimate(
                            side=TradeSide.BUY, instrument=instrument, quantity=qty, price=bar.open
                        )
                        holding = (bar.start, bar.open, qty, entry_cost)

            if holding is not None:
                entry_time, entry_price, qty, entry_cost = holding
                exit_price: Decimal | None = None
                exit_reason: str | None = None

                # 강제 청산 시각 이상이면 그 봉의 고가·저가를 보지 않고 즉시 시가로 청산한다(미래 정보 차단).
                if local_time >= session.force_flat_at:
                    exit_price = bar.open
                    exit_reason = "eod_flat"
                # 같은 봉 안에서 손절·익절이 함께 닿으면 보수적으로 손절을 먼저 적용한다.
                if exit_price is None and stop_loss_rate is not None:
                    stop_price = entry_price * (Decimal(1) - stop_loss_rate)
                    if bar.low <= stop_price:
                        exit_price = min(bar.open, stop_price)
                        exit_reason = "stop_loss"
                if exit_price is None and take_profit_rate is not None:
                    take_price = entry_price * (Decimal(1) + take_profit_rate)
                    if bar.high >= take_price:
                        exit_price = max(bar.open, take_price)
                        exit_reason = "take_profit"
                if exit_price is None and is_last:
                    exit_price = bar.close
                    exit_reason = "eod_flat"
                if exit_price is None and bar.start in exits:
                    exit_price = bar.close
                    exit_reason = "signal"

                if exit_price is not None and exit_reason is not None:
                    exit_cost = cost_model.estimate(
                        side=TradeSide.SELL, instrument=instrument, quantity=qty, price=exit_price
                    )
                    gross_pnl = (exit_price - entry_price) * qty
                    total_cost = entry_cost + exit_cost
                    trades.append(
                        IntradayTrade(
                            instrument=instrument,
                            day=day,
                            entry_time=entry_time,
                            entry_price=entry_price,
                            exit_time=bar.start,
                            exit_price=exit_price,
                            quantity=qty,
                            gross_pnl=gross_pnl,
                            cost=total_cost,
                            net_pnl=gross_pnl - total_cost,
                            exit_reason=exit_reason,
                        )
                    )
                    holding = None
                    pending_entry = False
                    continue

            if holding is None and bar.start in entries and local_time < session.entry_cutoff:
                pending_entry = True

    return tuple(trades)


def _affordable_qty(cost_model: CostModel, instrument: Instrument, price: Decimal, capital: Decimal) -> int:
    limit = int(capital // price)
    low, high = 0, limit
    while low < high:
        mid = (low + high + 1) // 2
        cost = cost_model.estimate(side=TradeSide.BUY, instrument=instrument, quantity=mid, price=price)
        if mid * price + cost <= capital:
            low = mid
        else:
            high = mid - 1
    return low
