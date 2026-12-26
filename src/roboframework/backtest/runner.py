"""목표 비중을 날마다 다음 거래일 시가로 체결해 보는 일 단위 백테스트.

@doc: knowledge/semantic/design/Backtest.md#5-일-단위-실행기
"""

import abc
from bisect import bisect_left
from collections import Counter
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal, getcontext, localcontext
from fractions import Fraction
from itertools import pairwise
from types import MappingProxyType

from roboframework.allocation import Allocation, CostModel, TradeSide, allocate
from roboframework.market import Currency, Instrument, require_decimal
from roboframework.models import HeldWeights, Moving, PortfolioDecision, TargetWeights

from .external import ExternalSource
from .fills import OPEN_FILL, FillModel
from .market_data import (
    DailyMarketData,
    DailyQuote,
    HistoryRow,
    PastMarketData,
    require_day,
)
from .metrics import (
    DailyRecord,
    PerformanceMetrics,
    compute_metrics,
    require_annualization,
)
from .price_limits import LockedInstruments, find_locked

_PRECISION = 60
_WEIGHT_UNIT = Decimal("1e-20")
_DEFAULT_SKIP_THRESHOLD = Decimal("0.005")
_DEFAULT_ANNUALIZATION = 252
# 마지막 거래 뒤 이 거래일 수를 넘게 정지된 채 행이 끝나면 0으로 본다. 긴 정지 뒤 크게 뛴 보유를 자르는 기준이기도 하다.
# @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
DELISTED_HALT_DAYS = 40
# 긴 정지 뒤 첫 봉의 시가나 종가가 마지막 평가 가격의 이 배수를 넘으면 정지 앞의 가격으로 자른다.
# @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
JUMP_LIMIT = 5


class Strategy(abc.ABC):
    """그날까지의 시세로 다음 거래일의 목표 비중을 내는 추상 클래스.

    @doc: knowledge/semantic/design/Backtest.md#51-strategy
    """

    @abc.abstractmethod
    def decide(self, market: PastMarketData) -> TargetWeights:
        """목표 비중을 정한다. 결과의 as_of는 market.as_of와 같아야 한다."""

    def trades_after(self, market: PastMarketData) -> bool:
        """이날의 결정으로 다음 거래일에 매매하면 참. 바꾸지 않으면 날마다 매매한다."""
        return True


@dataclass(frozen=True, slots=True, kw_only=True)
class Account:
    """계좌(몫) 하나의 그날 장 마감 상태와, 앞 결정이 남긴 옮기는 중인 종목.

    @doc: knowledge/semantic/design/Backtest.md#51-strategy
    """

    holdings: HeldWeights
    shares: Mapping[Instrument, int]
    prices: Mapping[Instrument, Decimal]
    equity: Decimal
    moving: Mapping[Instrument, Moving]
    skip_threshold: Decimal

    def smallest_step(self, price: Decimal) -> Decimal:
        """한 번에 옮길 수 있는 가장 작은 비중: 건너뛰기 기준과 한 주의 비중 가운데 큰 쪽."""
        return min(Decimal(1), max(self.skip_threshold, price / self.equity))


class HoldingStrategy(abc.ABC):
    """지금 보유와 옮기는 중인 종목을 보고 포트폴리오 결정을 내는 추상 클래스.

    @doc: knowledge/semantic/design/Backtest.md#51-strategy
    """

    @abc.abstractmethod
    def decide(self, market: PastMarketData, account: Account) -> PortfolioDecision:
        """결정을 낸다. 목표의 as_of는 market.as_of와 같아야 한다."""

    def trades_after(self, market: PastMarketData) -> bool:
        """이날의 결정으로 다음 거래일에 매매하면 참. 바꾸지 않으면 날마다 매매한다."""
        return True


type AnyStrategy = Strategy | HoldingStrategy


@dataclass(frozen=True, slots=True, kw_only=True)
class Delisting:
    """상장폐지로 현금이나 0이 된 보유 하나.

    @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
    """

    instrument: Instrument
    day: date
    last_traded: date | None
    halted_days: int
    quantity: int
    price: Decimal
    value: Decimal
    is_zeroed: bool
    unpriced_day: date | None

    def to_document(self) -> dict[str, object]:
        """결과의 요약에 적을 JSON 값."""
        return {
            "instrument": self.instrument.symbol,
            "day": self.day.isoformat(),
            "last_traded": None if self.last_traded is None else self.last_traded.isoformat(),
            "halted_days": self.halted_days,
            "quantity": self.quantity,
            "price": float(self.price),
            "value": float(self.value),
            "is_zeroed": self.is_zeroed,
            "unpriced_day": None if self.unpriced_day is None else self.unpriced_day.isoformat(),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class CappedJump:
    """긴 정지 뒤 크게 뛰어 정지 앞의 가격으로 자른 보유 하나.

    @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
    """

    instrument: Instrument
    day: date
    halted_days: int
    before: Decimal
    open: Decimal
    close: Decimal

    def to_document(self) -> dict[str, object]:
        """결과의 요약에 적을 JSON 값."""
        return {
            "instrument": self.instrument.symbol,
            "day": self.day.isoformat(),
            "halted_days": self.halted_days,
            "before": float(self.before),
            "open": float(self.open),
            "close": float(self.close),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class BacktestResult:
    """백테스트 한 번의 자세한 결과.

    @doc: knowledge/semantic/design/Backtest.md#53-backtestresult
    """

    records: tuple[DailyRecord, ...]
    initial_equity: Decimal
    initial_index: Decimal
    metrics: PerformanceMetrics
    trades: Mapping[date, Mapping[Instrument, int]]
    total_cost: Decimal
    costs: Mapping[date, Decimal]
    halted: Mapping[date, frozenset[Instrument]]
    blocked_buys: Mapping[date, Mapping[Instrument, int]]
    blocked_sells: Mapping[date, Mapping[Instrument, int]]
    holdings: Mapping[Instrument, int]
    moving: tuple[Mapping[date, Mapping[Instrument, Moving]], ...] = ()
    delisted: tuple[Delisting, ...] = ()
    capped: tuple[CappedJump, ...] = ()
    reappeared: frozenset[Instrument] = frozenset()

    @property
    def reappeared_count(self) -> int:
        """행이 끊겼다 다시 나와 폐지로 보지 않은 보유 종목의 수."""
        return len(self.reappeared)

    @property
    def blocked_buy_count(self) -> int:
        """상한가로 잠겨 사지 못한 횟수."""
        return sum(sum(orders.values()) for orders in self.blocked_buys.values())

    @property
    def blocked_sell_count(self) -> int:
        """하한가로 잠겨 팔지 못한 횟수."""
        return sum(sum(orders.values()) for orders in self.blocked_sells.values())


def delisting_document(result: BacktestResult) -> dict[str, object]:
    """결과의 요약에 더할 폐지 셈의 값. 있는 것만 넣어, 없으면 빈 dict다.

    @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
    """
    found: dict[str, object] = {}
    if result.delisted:
        found["delisted"] = [item.to_document() for item in result.delisted]
    if result.capped:
        found["capped"] = [item.to_document() for item in result.capped]
    if result.reappeared:
        found["reappeared_count"] = result.reappeared_count
    return found


@dataclass(frozen=True, slots=True, kw_only=True)
class UniverseCheck:
    """같은 전략을 모든 종목과 작은 종목군으로 실행한 두 결과.

    @doc: knowledge/semantic/design/Backtest.md#54-작은-종목군-검사
    """

    full: BacktestResult
    restricted: BacktestResult


def run_backtest(
    *,
    data: DailyMarketData,
    strategy: AnyStrategy,
    start: date,
    end: date,
    initial_cash: Decimal,
    cost_model: CostModel,
    universe: Collection[Instrument] | None = None,
    skip_threshold: Decimal = _DEFAULT_SKIP_THRESHOLD,
    annualization: int = _DEFAULT_ANNUALIZATION,
    fill: FillModel = OPEN_FILL,
) -> BacktestResult:
    """기간의 거래일마다 결정하고 체결해 결과와 지표를 낸다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """
    _require_strategy(strategy)
    require_run_settings(initial_cash, cost_model, skip_threshold, annualization)
    allowed = None if universe is None else _require_universe(universe)
    visible = PastMarketData(data, require_day(end, "end"))
    if allowed is not None:
        visible = PastMarketData(_UniverseMarketData(visible, allowed), end)
    _require_fill(fill)
    run = _Run(strategy, _Portfolio(initial_cash, cost_model, skip_threshold, fill), allowed)
    days = _days_with_previous(visible.trading_days(), start, end)
    _step_through(visible, days, [run], _Listings(data))
    return run.finish(visible.index_close(days[0]), annualization)


def run_tranches(
    *,
    data: DailyMarketData,
    strategies: Sequence[AnyStrategy],
    start: date,
    end: date,
    initial_cash: Decimal,
    cost_model: CostModel,
    skip_threshold: Decimal = _DEFAULT_SKIP_THRESHOLD,
    annualization: int = _DEFAULT_ANNUALIZATION,
    fill: FillModel = OPEN_FILL,
) -> BacktestResult:
    """돈을 전략의 수로 나눠 서로 다른 계좌처럼 함께 실행하고 하나로 합친다.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """
    if not strategies:
        raise ValueError("strategies must not be empty")
    for strategy in strategies:
        _require_strategy(strategy)
    require_run_settings(initial_cash, cost_model, skip_threshold, annualization)
    _require_fill(fill)
    visible = PastMarketData(data, require_day(end, "end"))
    days = _days_with_previous(visible.trading_days(), start, end)
    runs = [
        _Run(strategy, _Portfolio(cash, cost_model, skip_threshold, fill), None)
        for strategy, cash in zip(
            strategies, _split_cash(initial_cash, len(strategies)), strict=True
        )
    ]
    # 함께 실행해야 하루의 시세를 몫마다 다시 만들지 않는다.
    _step_through(visible, days, runs, _Listings(data))
    initial_index = visible.index_close(days[0])
    results = [run.finish(initial_index, annualization) for run in runs]
    return results[0] if len(results) == 1 else _merge(results, annualization)


def check_universe(
    *,
    data: DailyMarketData,
    strategy: AnyStrategy,
    universe: Collection[Instrument],
    start: date,
    end: date,
    initial_cash: Decimal,
    cost_model: CostModel,
    skip_threshold: Decimal = _DEFAULT_SKIP_THRESHOLD,
    annualization: int = _DEFAULT_ANNUALIZATION,
    fill: FillModel = OPEN_FILL,
) -> UniverseCheck:
    """같은 전략을 모든 종목과 준 종목군으로 한 번씩 실행한다.

    @doc: knowledge/semantic/design/Backtest.md#54-작은-종목군-검사
    """
    allowed = _require_universe(universe)

    def run(instruments: Collection[Instrument] | None) -> BacktestResult:
        return run_backtest(
            data=data,
            strategy=strategy,
            start=start,
            end=end,
            initial_cash=initial_cash,
            cost_model=cost_model,
            universe=instruments,
            skip_threshold=skip_threshold,
            annualization=annualization,
            fill=fill,
        )

    return UniverseCheck(full=run(None), restricted=run(allowed))


def require_run_settings(
    initial_cash: object, cost_model: object, skip_threshold: object, annualization: object
) -> None:
    """실행의 돈과 비용 설정을 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """
    if require_decimal(initial_cash, "initial_cash") <= 0:
        raise ValueError(f"initial_cash must be positive, got {initial_cash}")
    if not isinstance(cost_model, CostModel):
        raise TypeError(f"cost_model must be CostModel, got {type(cost_model).__name__}")
    if not 0 <= require_decimal(skip_threshold, "skip_threshold") <= 1:
        raise ValueError(f"skip_threshold must be in [0, 1], got {skip_threshold}")
    require_annualization(annualization)


class _Run:
    """계좌 하나의 전략과 보유를 하루씩 앞으로 보낸다."""

    def __init__(
        self,
        strategy: AnyStrategy,
        portfolio: "_Portfolio",
        allowed: frozenset[Instrument] | None,
    ) -> None:
        self._strategy = strategy
        # 포트폴리오 전략이 낸 옮기는 중인 종목. 다음 결정에 그대로 넘긴다.
        self._moving: Mapping[Instrument, Moving] = MappingProxyType({})
        self._moving_by_day: dict[date, Mapping[Instrument, Moving]] = {}
        self._portfolio = portfolio
        self._allowed = allowed
        self._initial_equity = portfolio.cash
        self._records: list[DailyRecord] = []
        self._trades: dict[date, Mapping[Instrument, int]] = {}
        self._costs: dict[date, Decimal] = {}
        self._halted: dict[date, frozenset[Instrument]] = {}
        self._blocked_buys: dict[date, Mapping[Instrument, int]] = {}
        self._blocked_sells: dict[date, Mapping[Instrument, int]] = {}
        self._delisted: list[Delisting] = []
        self._capped: list[CappedJump] = []
        self._reappeared: set[Instrument] = set()
        # 앞 거래일 장 마감에 봉이 없던 보유. 긴 정지 뒤 크게 뛴 것을 찾는 데 쓴다.
        self._unpriced: frozenset[Instrument] = frozenset()

    def decide(self, past: PastMarketData) -> "_Decided | None":
        """다음 거래일에 매매할 목표 비중과 그대로 둘 종목. 매매하지 않으면 None."""
        # 첫날에는 늘 매매한다. 아니면 다음에 매매하는 날까지 현금만 들고 있게 된다.
        if self._records and not _trades_after(self._strategy, past):
            return None
        strategy = self._strategy
        if isinstance(strategy, Strategy):
            return _Decided(target=_decide(strategy, past, self._allowed))
        account = self._account()
        decision = strategy.decide(past, account)
        if not isinstance(decision, PortfolioDecision):
            raise TypeError(
                f"decide must return PortfolioDecision, got {type(decision).__name__}"
            )
        _check_target(decision.target, past, self._allowed)
        self._moving = decision.moving
        return _Decided(
            target=decision.target,
            kept=decision.kept,
            held=account.holdings.weights,
        )

    def trade(
        self, day: date, decided: "_Decided | None", market: "_OpenMarket", index_value: Decimal
    ) -> None:
        """그날의 배율을 적용하고 시가로 체결해 종가로 평가한다."""
        portfolio = self._portfolio
        # 세율이 날마다 다른 비용 모델은 그날의 것으로 바꾼다. 아니면 그대로다.
        portfolio.use_day(day)
        with localcontext() as context:
            context.prec = _PRECISION
            portfolio.apply_share_factors(market.quotes)
            if market.listings is not None:
                self._settle(day, market, market.listings)
            # 자른 보유가 없으면 받은 매핑 그대로다.
            opens = portfolio.capped(market.opens)
            closes = portfolio.capped(market.closes)
            paid = portfolio.total_cost
            orders = (
                portfolio.sell_leftovers(opens, market.locked, day, market.quotes)
                if decided is None
                else portfolio.rebalance(
                    decided.target, opens, market.locked, decided.kept, day, market.quotes
                )
            )
            if isinstance(self._strategy, HoldingStrategy):
                self._keep_moving(day, decided, orders, opens)
            traded = orders.trades
            if traded:
                self._trades[day] = MappingProxyType(traded)
            if orders.blocked_buys:
                self._blocked_buys[day] = _count_once(orders.blocked_buys)
            if orders.blocked_sells:
                self._blocked_sells[day] = _count_once(orders.blocked_sells)
            if portfolio.total_cost != paid:
                self._costs[day] = portfolio.total_cost - paid
            portfolio.mark(closes)
            without_price = frozenset(portfolio.holdings.keys() - market.closes.keys())
            if without_price:
                self._halted[day] = without_price
            self._unpriced = without_price
            self._records.append(_record(day, portfolio, traded, orders.prices, index_value))

    def _settle(self, day: date, market: "_OpenMarket", listings: "_Listings") -> None:
        """행이 끝나 다시 나오지 않는 보유를 현금이나 0으로 바꾸고, 긴 정지 뒤 크게 뛴 보유의 가격을 자른다."""
        portfolio = self._portfolio
        for instrument in [i for i in portfolio.holdings if i not in market.quotes]:
            ending = listings.ending(instrument, day)
            if ending is None:
                self._reappeared.add(instrument)
                continue
            quantity = portfolio.holdings[instrument]
            price = portfolio.mark_of(instrument)
            is_zeroed = ending.halted_days > DELISTED_HALT_DAYS
            value = Decimal(0) if is_zeroed else quantity * price
            portfolio.delist(instrument, value)
            self._delisted.append(
                Delisting(
                    instrument=instrument, day=day, last_traded=ending.last_traded,
                    halted_days=ending.halted_days, quantity=quantity, price=price, value=value,
                    is_zeroed=is_zeroed, unpriced_day=ending.unpriced_day,
                )
            )  # fmt: skip
        returned = sorted(
            (i for i in self._unpriced if i in portfolio.holdings and i in market.opens),
            key=lambda item: item.symbol,
        )
        for instrument in returned:
            halted_days = listings.halted_days(instrument, day)
            if halted_days <= DELISTED_HALT_DAYS:
                continue
            bar = market.quotes[instrument].bar
            before = portfolio.mark_of(instrument)
            if bar is None or max(bar.open, bar.close) <= before * JUMP_LIMIT:
                continue
            portfolio.cap(instrument, before)
            self._capped.append(
                CappedJump(
                    instrument=instrument, day=day, halted_days=halted_days, before=before,
                    open=bar.open, close=bar.close,
                )
            )  # fmt: skip

    def finish(self, initial_index: Decimal, annualization: int) -> BacktestResult:
        """지금까지의 기록과 지표."""
        return BacktestResult(
            records=tuple(self._records),
            initial_equity=self._initial_equity,
            initial_index=initial_index,
            metrics=compute_metrics(
                self._records,
                initial_equity=self._initial_equity,
                initial_index=initial_index,
                annualization=annualization,
            ),
            trades=MappingProxyType(self._trades),
            total_cost=self._portfolio.total_cost,
            costs=MappingProxyType(self._costs),
            halted=MappingProxyType(self._halted),
            blocked_buys=MappingProxyType(self._blocked_buys),
            blocked_sells=MappingProxyType(self._blocked_sells),
            holdings=MappingProxyType(dict(self._portfolio.holdings)),
            moving=(MappingProxyType(self._moving_by_day),),
            delisted=tuple(self._delisted),
            capped=tuple(self._capped),
            reappeared=frozenset(self._reappeared),
        )

    def _keep_moving(
        self,
        day: date,
        decided: "_Decided | None",
        orders: "_Orders",
        opens: Mapping[Instrument, Decimal],
    ) -> None:
        """막힌 주문의 표시를 되돌리고, 보유에서 사라진 종목의 표시를 지워 다음 결정까지 둔다."""
        holdings = self._portfolio.holdings
        moving = self._moving
        if decided is not None:
            moving = _restore_moving(moving, decided, orders, holdings, opens)
        # 상한가로 첫걸음을 못 산 종목처럼 보유에 없는 종목은 지우고 다음에 새로 고른다(4.1).
        self._moving = MappingProxyType({i: m for i, m in moving.items() if i in holdings})
        if self._moving:
            self._moving_by_day[day] = self._moving

    def _account(self) -> Account:
        portfolio = self._portfolio
        equity = portfolio.equity()
        weights = {
            instrument: (quantity * portfolio.mark_of(instrument) / equity).quantize(
                _WEIGHT_UNIT, rounding=ROUND_FLOOR
            )
            for instrument, quantity in portfolio.holdings.items()
        }
        return Account(
            holdings=HeldWeights(weights=weights, cash=1 - sum(weights.values(), Decimal(0))),
            shares=MappingProxyType(dict(portfolio.holdings)),
            prices=MappingProxyType({i: portfolio.mark_of(i) for i in portfolio.holdings}),
            equity=equity,
            moving=self._moving,
            skip_threshold=portfolio.skip_threshold,
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class _Decided:
    """다음 거래일에 매매할 목표와, 그대로 둘 종목, 결정할 때의 보유 비중."""

    target: TargetWeights
    kept: frozenset[Instrument] = frozenset()
    held: Mapping[Instrument, Decimal] = MappingProxyType({})


def _restore_moving(
    moving: Mapping[Instrument, Moving],
    decided: _Decided,
    orders: "_Orders",
    holdings: Mapping[Instrument, int],
    opens: Mapping[Instrument, Decimal],
) -> Mapping[Instrument, Moving]:
    """막혀서 못 낸 주문의 종목을 옮기는 중으로 다시 적는다. 이미 적힌 것은 그대로 둔다."""
    restored = dict(moving)
    target = decided.target.weights
    for instrument in orders.blocked_buys:
        if instrument in holdings:
            restored.setdefault(instrument, Moving.BUYING)
    blocked = set(orders.blocked_sells)
    # 거래가 없어 사고팔지 못한 보유도 같다. 그대로 두기로 한 종목은 뺀다.
    blocked |= {i for i in holdings if i not in opens and i not in decided.kept}
    for instrument in blocked:
        wanted = target.get(instrument, Decimal(0))
        held = decided.held.get(instrument, Decimal(0))
        if wanted == 0:
            restored.setdefault(instrument, Moving.SELLING)
        elif wanted < held:
            restored.setdefault(instrument, Moving.REDUCING)
        elif wanted > held:
            restored.setdefault(instrument, Moving.BUYING)
    return MappingProxyType(restored)


@dataclass(frozen=True, slots=True)
class _OpenMarket:
    """하루의 시세와, 거래가 있던 종목의 시가와 종가, 잠긴 종목."""

    quotes: Mapping[Instrument, DailyQuote]
    opens: Mapping[Instrument, Decimal]
    closes: Mapping[Instrument, Decimal]
    locked: LockedInstruments
    # 상장폐지된 보유를 가리는 시세 전체. None이면 폐지를 셈하지 않는다.
    listings: "_Listings | None" = None


@dataclass(frozen=True, slots=True)
class _Ending:
    """행이 끝나 다시 나오지 않는 종목의 마지막 거래와 그 뒤 정지한 거래일 수."""

    last_traded: date | None
    halted_days: int
    unpriced_day: date | None


class _Listings:
    """실행기가 받은 시세 전체에서 보유의 행이 다시 나오는지와 마지막 거래를 찾는다. 전략에는 주지 않는다."""

    def __init__(self, data: DailyMarketData) -> None:
        self._data = data
        self._days: Sequence[date] | None = None
        self._positions: dict[date, int] = {}
        self._endings: dict[tuple[Instrument, date], _Ending | None] = {}

    def ending(self, instrument: Instrument, day: date) -> _Ending | None:
        """day에 행이 없는 종목이 뒤에 다시 나오면 None, 아니면 마지막 거래."""
        key = (instrument, day)
        if key not in self._endings:
            ending = None
            if self._data.next_listed_day(instrument, day) is None:
                last, halted_days = self._last_trade(instrument, day)
                unpriced = None
                if last is not None:
                    quote = self._data.quotes(last).get(instrument)
                    if quote is None or quote.bar is None:
                        unpriced = last
                ending = _Ending(last, halted_days, unpriced)
            self._endings[key] = ending
        return self._endings[key]

    def halted_days(self, instrument: Instrument, day: date) -> int:
        """원주가로 마지막 거래된 날 다음 날부터 day 앞날까지의 거래일 수."""
        return self._last_trade(instrument, day)[1]

    def _last_trade(self, instrument: Instrument, day: date) -> tuple[date | None, int]:
        if self._days is None:
            self._days = self._data.trading_days()
            self._positions = {item: number for number, item in enumerate(self._days)}
        position = self._positions[day]
        last = self._data.last_traded_day(instrument, self._days[position - 1]) if position else None
        if last is None:
            return None, position
        return last, position - self._positions[last] - 1


@dataclass(frozen=True, slots=True, kw_only=True)
class _Orders:
    """하루의 체결과, 잠겨서 체결되지 않은 주문."""

    trades: dict[Instrument, int]
    blocked_buys: frozenset[Instrument]
    blocked_sells: frozenset[Instrument]
    # 체결한 가격. 시가에 체결하면 시가 그대로다.
    prices: Mapping[Instrument, Decimal]


def _step_through(
    visible: PastMarketData, days: Sequence[date], runs: Sequence[_Run], listings: _Listings | None = None
) -> None:
    before = visible.quotes(days[0])
    for previous, day in pairwise(days):
        past = PastMarketData(visible, previous)
        targets = [run.decide(past) for run in runs]
        quotes = visible.quotes(day)
        bars = {i: quote.bar for i, quote in quotes.items() if quote.bar is not None}
        market = _OpenMarket(
            quotes,
            {instrument: bar.open for instrument, bar in bars.items()},
            {instrument: bar.close for instrument, bar in bars.items()},
            find_locked(quotes, before),
            listings,
        )
        before = quotes
        index_value = visible.index_close(day)
        for run, target in zip(runs, targets, strict=True):
            run.trade(day, target, market, index_value)


def _split_cash(cash: Decimal, count: int) -> list[Decimal]:
    """1원 단위로 똑같이 나누고 남는 돈은 첫 몫에 더한다."""
    share = cash if count == 1 else cash // count
    if share <= 0:
        raise ValueError(f"initial_cash {cash} is too small for {count} tranches")
    return [cash - share * (count - 1), *[share] * (count - 1)]


def _merge(results: Sequence[BacktestResult], annualization: int) -> BacktestResult:
    """같은 날짜로 실행한 계좌들을 하나로 본 결과."""
    with localcontext() as context:
        context.prec = _PRECISION
        records = [
            _merge_records(same_day)
            for same_day in zip(*(result.records for result in results), strict=True)
        ]
        initial_equity = sum((result.initial_equity for result in results), Decimal(0))
        total_cost = sum((result.total_cost for result in results), Decimal(0))
        costs = {
            record.day: sum(
                (result.costs.get(record.day, Decimal(0)) for result in results), Decimal(0)
            )
            for record in records
        }
    halted = {
        record.day: frozenset().union(*(result.halted.get(record.day, ()) for result in results))
        for record in records
    }
    return BacktestResult(
        records=tuple(records),
        initial_equity=initial_equity,
        initial_index=results[0].initial_index,
        metrics=compute_metrics(
            records,
            initial_equity=initial_equity,
            initial_index=results[0].initial_index,
            annualization=annualization,
        ),
        trades=_add_by_day([result.trades for result in results]),
        total_cost=total_cost,
        costs=MappingProxyType({day: cost for day, cost in costs.items() if cost}),
        halted=MappingProxyType({day: items for day, items in halted.items() if items}),
        blocked_buys=_add_by_day([result.blocked_buys for result in results]),
        blocked_sells=_add_by_day([result.blocked_sells for result in results]),
        holdings=_add_shares(result.holdings for result in results),
        moving=tuple(marks for result in results for marks in result.moving),
        delisted=tuple(item for result in results for item in result.delisted),
        capped=tuple(item for result in results for item in result.capped),
        reappeared=frozenset().union(*(result.reappeared for result in results)),
    )


def _merge_records(records: Sequence[DailyRecord]) -> DailyRecord:
    def total(name: str) -> Decimal:
        return sum((getattr(record, name) for record in records), Decimal(0))

    equity = total("equity")
    values: dict[Instrument, Decimal] = {}
    for record in records:
        for instrument, weight in record.weights.items():
            values[instrument] = values.get(instrument, Decimal(0)) + weight * record.equity
    return DailyRecord(
        day=records[0].day,
        equity=equity,
        cash=total("cash"),
        buy_amount=total("buy_amount"),
        sell_amount=total("sell_amount"),
        weights={instrument: value / equity for instrument, value in values.items()},
        index_value=records[0].index_value,
    )


def _count_once(instruments: Iterable[Instrument]) -> Mapping[Instrument, int]:
    return MappingProxyType(dict.fromkeys(instruments, 1))


def _add_by_day(
    groups: Sequence[Mapping[date, Mapping[Instrument, int]]],
) -> Mapping[date, Mapping[Instrument, int]]:
    """날마다 종목별 수를 더한다. 더해서 0인 종목과 남는 종목이 없는 날은 뺀다."""
    days = sorted(set().union(*groups))
    added = {day: _add_shares(group[day] for group in groups if day in group) for day in days}
    return MappingProxyType({day: counts for day, counts in added.items() if counts})


def _add_shares(groups: Iterable[Mapping[Instrument, int]]) -> Mapping[Instrument, int]:
    total: Counter[Instrument] = Counter()
    for group in groups:
        total.update(group)
    return MappingProxyType({item: count for item, count in total.items() if count})


class _UniverseMarketData(DailyMarketData):
    """정한 종목의 시세만 보여 준다."""

    def __init__(self, source: DailyMarketData, universe: frozenset[Instrument]) -> None:
        self._source = source
        self._universe = universe

    def trading_days(self) -> Sequence[date]:
        return self._source.trading_days()

    def quotes(self, day: date) -> Mapping[Instrument, DailyQuote]:
        quotes = self._source.quotes(day)
        return {i: quote for i, quote in quotes.items() if i in self._universe}

    def external_source(self) -> ExternalSource | None:
        return self._source.external_source()

    def history_rows(self, day: date) -> Sequence[HistoryRow] | None:
        rows = self._source.history_rows(day)
        if rows is None:
            return None
        return [row for row in rows if row[0] in self._universe]

    def index_close(self, day: date) -> Decimal:
        return self._source.index_close(day)

    def risk_free_rate(self, day: date) -> Decimal:
        return self._source.risk_free_rate(day)


class _Portfolio:
    """현금과 보유, 종목별 마지막 평가 가격을 이어 간다.

    총자산과 보유 비중은 (문맥의 정밀도, 반올림)마다 캐시하고, 현금·보유·평가 가격이 바뀌면 비운다.
    보유와 평가 가격의 사전은 이 클래스의 메서드로만 고친다(통째로 바꾸는 것은 된다).
    """

    def __init__(
        self,
        cash: Decimal,
        cost_model: CostModel,
        skip_threshold: Decimal,
        fill: FillModel = OPEN_FILL,
    ) -> None:
        self._equities: dict[tuple[int, str], Decimal] = {}
        self._weights: dict[tuple[int, str], dict[Instrument, Decimal]] = {}
        self.cash = cash
        self.holdings = {}
        self.total_cost = Decimal(0)
        self._marks = {}
        # 하한가로 팔지 못한 종목과, 다 팔고 난 뒤에 남길 수량.
        self._unsold: dict[Instrument, int] = {}
        # 긴 정지 뒤 크게 뛰어 자른 보유의 가격 상한(그날 기준의 한 주 가격).
        self._caps: dict[Instrument, Decimal] = {}
        self._cost_model = cost_model
        self._skip_threshold = skip_threshold
        self._fill = fill

    @property
    def skip_threshold(self) -> Decimal:
        return self._skip_threshold

    def use_day(self, day: date) -> None:
        """그날 체결하는 주문의 비용 모델로 바꾼다."""
        self._cost_model = self._cost_model.on(day)

    @property
    def cash(self) -> Decimal:
        return self._cash

    @cash.setter
    def cash(self, value: Decimal) -> None:
        self._cash = value
        self._changed()

    @property
    def holdings(self) -> dict[Instrument, int]:
        return self._holdings

    @holdings.setter
    def holdings(self, value: dict[Instrument, int]) -> None:
        self._holdings = value
        self._changed()

    @property
    def _marks(self) -> dict[Instrument, Decimal]:
        return self._mark_values

    @_marks.setter
    def _marks(self, value: dict[Instrument, Decimal]) -> None:
        self._mark_values = value
        self._changed()

    def _changed(self) -> None:
        """상태가 바뀌었으니 총자산과 비중을 다시 센다."""
        if self._equities:
            self._equities.clear()
        if self._weights:
            self._weights.clear()

    def mark_of(self, instrument: Instrument) -> Decimal:
        return self._marks[instrument]

    def apply_share_factors(self, quotes: Mapping[Instrument, DailyQuote]) -> None:
        for instrument, quantity in list(self.holdings.items()):
            quote = quotes.get(instrument)
            if quote is None or quote.share_factor == 1:
                continue
            factor = quote.share_factor
            exact = quantity * factor
            whole = int(exact)
            mark = self._marks[instrument] * factor.denominator / factor.numerator
            self.cash += _multiply(exact - whole, mark)
            self._marks[instrument] = mark
            if instrument in self._caps:
                self._caps[instrument] = self._caps[instrument] * factor.denominator / factor.numerator
            self._changed()
            if instrument in self._unsold:
                self._unsold[instrument] = int(self._unsold[instrument] * factor)
            self._set_holding(instrument, whole)

    def delist(self, instrument: Instrument, value: Decimal) -> None:
        """상장폐지된 보유를 value의 현금으로 바꾼다. 비용은 매기지 않는다."""
        self.cash += value
        self._set_holding(instrument, 0)

    def cap(self, instrument: Instrument, price: Decimal) -> None:
        """그 보유의 가격을 price로 자른다. 다 팔거나 폐지로 바꿀 때까지 이어진다."""
        self._caps[instrument] = price

    def capped(self, prices: Mapping[Instrument, Decimal]) -> Mapping[Instrument, Decimal]:
        """자른 보유의 가격을 상한으로 낮춘 매핑. 자른 것이 없으면 받은 매핑 그대로다."""
        if not self._caps:
            return prices
        changed = {i: min(prices[i], cap) for i, cap in self._caps.items() if i in prices}
        return {**prices, **changed}

    def _capped_price(self, instrument: Instrument, price: Decimal) -> Decimal:
        cap = self._caps.get(instrument)
        return price if cap is None else min(price, cap)

    def rebalance(
        self,
        target: TargetWeights,
        opens: Mapping[Instrument, Decimal],
        locked: LockedInstruments,
        kept: frozenset[Instrument] = frozenset(),
        day: date | None = None,
        quotes: Mapping[Instrument, DailyQuote] | None = None,
    ) -> _Orders:
        """목표 비중에 맞춘다. 잠겨서 안 되는 주문이 있으면 그 종목을 묶고 다시 나눈다.

        주식 수는 시가로 정하고, 체결 모델이 open이 아니면 뽑은 가격에 체결한다.
        """
        blocked_buys: frozenset[Instrument] = frozenset()
        unsold: dict[Instrument, int] = {}
        stuck: frozenset[Instrument] = frozenset()
        while True:
            allocation = self._allocate(target, opens, stuck, kept)
            trades = {} if allocation is None else allocation.trades
            buys = frozenset(i for i, change in trades.items() if change > 0 and i in locked.up)
            sells = {i for i, change in trades.items() if change < 0 and i in locked.down}
            if not buys and not sells:
                break
            # 결정이 원한 매도는 처음 나눌 때의 것뿐이다. 뒤의 것은 묶인 종목 때문에 나머지를
            # 줄이느라 생긴 것이라, 막기만 하고 나중에 팔지 않는다.
            if not stuck:
                unsold = {i: self.holdings[i] + trades[i] for i in sells}
            blocked_buys |= buys
            stuck |= buys | sells
        # 새 결정이 앞의 주문을 대신하지만, 거래가 없어 주문하지 못한 종목은 계속 팔 것으로 둔다.
        waiting = {i: 0 for i in self._unsold if i not in opens and not target.weights.get(i)}
        self._unsold = waiting | unsold
        prices: Mapping[Instrument, Decimal] = opens
        if allocation is not None:
            if self._fill.is_open or not trades:
                self.cash = allocation.cash[Currency.KRW]
                self.total_cost += allocation.total_cost
            else:
                trades, prices = self._fill_at_drawn(trades, _require_day_quotes(day, quotes))
            self._apply(trades, prices)
        return _Orders(
            trades=dict(trades),
            blocked_buys=blocked_buys,
            blocked_sells=frozenset(unsold),
            prices=prices,
        )

    def _fill_at_drawn(
        self, trades: Mapping[Instrument, int], market: tuple[date, Mapping[Instrument, DailyQuote]]
    ) -> tuple[dict[Instrument, int], dict[Instrument, Decimal]]:
        """시가로 정한 수량을 뽑은 가격에 체결한다. 돈이 모자라면 사는 수량을 줄여 현금을 음수로 두지 않는다."""
        day, quotes = market
        prices = {
            i: self._capped_price(
                i,
                self._fill.price(
                    day=day,
                    instrument=i,
                    side=TradeSide.BUY if change > 0 else TradeSide.SELL,
                    bar=quotes[i].bar,  # type: ignore[arg-type]
                ),
            )
            for i, change in trades.items()
        }
        cash = self.cash
        for instrument, change in trades.items():
            if change < 0:
                cost = self._cost_model.estimate(
                    side=TradeSide.SELL, instrument=instrument, quantity=-change, price=prices[instrument]
                )
                cash += -change * prices[instrument] - cost
                self.total_cost += cost
        buys = {i: change for i, change in trades.items() if change > 0}
        needed = self._spend(buys, prices)
        if needed > cash:
            # 모든 매수를 같은 비율로 줄이고, 그래도 모자라면 금액이 큰 것부터 한 주씩 뺀다.
            buys = {i: int(quantity * cash / needed) for i, quantity in buys.items()}
            while self._spend(buys, prices) > cash:
                largest = max(
                    (i for i, quantity in buys.items() if quantity > 0),
                    key=lambda i: (buys[i] * prices[i], i.symbol),
                )
                buys[largest] -= 1
            buys = {i: quantity for i, quantity in buys.items() if quantity > 0}
        for instrument, quantity in buys.items():
            cost = self._cost_model.estimate(
                side=TradeSide.BUY, instrument=instrument, quantity=quantity, price=prices[instrument]
            )
            cash -= quantity * prices[instrument] + cost
            self.total_cost += cost
        self.cash = cash
        filled = {i: change for i, change in trades.items() if change < 0} | buys
        return filled, {i: prices[i] for i in filled}

    def _spend(self, buys: Mapping[Instrument, int], prices: Mapping[Instrument, Decimal]) -> Decimal:
        """사는 데 드는 돈(금액과 비용)."""
        return sum(
            (
                quantity * prices[i]
                + self._cost_model.estimate(
                    side=TradeSide.BUY, instrument=i, quantity=quantity, price=prices[i]
                )
                for i, quantity in buys.items()
                if quantity > 0
            ),
            Decimal(0),
        )

    def sell_leftovers(
        self,
        opens: Mapping[Instrument, Decimal],
        locked: LockedInstruments,
        day: date | None = None,
        quotes: Mapping[Instrument, DailyQuote] | None = None,
    ) -> _Orders:
        """하한가로 못 판 주문만 낸다. 오늘도 팔 수 없으면 남겨 둔다."""
        blocked = frozenset(self._unsold.keys() & locked.down)
        trades: dict[Instrument, int] = {}
        prices = dict(opens)
        for instrument in [i for i in self._unsold if i in opens and i not in blocked]:
            quantity = self.holdings.get(instrument, 0) - self._unsold.pop(instrument)
            if quantity <= 0:
                continue
            price = opens[instrument]
            if not self._fill.is_open:
                found, bars = _require_day_quotes(day, quotes)
                price = self._capped_price(
                    instrument,
                    self._fill.price(
                        day=found, instrument=instrument, side=TradeSide.SELL, bar=bars[instrument].bar  # type: ignore[arg-type]
                    ),
                )
                prices[instrument] = price
            cost = self._cost_model.estimate(
                side=TradeSide.SELL, instrument=instrument, quantity=quantity, price=price
            )
            self.cash += quantity * price - cost
            self.total_cost += cost
            trades[instrument] = -quantity
        self._apply(trades, prices)
        return _Orders(trades=trades, blocked_buys=frozenset(), blocked_sells=blocked, prices=prices)

    def _allocate(
        self,
        target: TargetWeights,
        opens: Mapping[Instrument, Decimal],
        stuck: Collection[Instrument],
        kept: frozenset[Instrument] = frozenset(),
    ) -> Allocation | None:
        """거래가 없거나 stuck에 든 종목을 지금 수량에 묶고 나눈다. 쓸 돈이 없으면 None."""
        prices = {i: price for i, price in opens.items() if i not in stuck} if stuck else opens
        tradable = {i: quantity for i, quantity in self.holdings.items() if i in prices}
        frozen_value = sum(
            (
                quantity * opens.get(i, self._marks[i])
                for i, quantity in self.holdings.items()
                if i not in tradable
            ),
            Decimal(0),
        )
        budget = self.cash + sum((q * prices[i] for i, q in tradable.items()), Decimal(0))
        if budget <= 0:
            return None
        scale = (budget + frozen_value) / budget
        return allocate(
            target=_fit_target(target, prices, scale),
            holdings=tradable,
            cash={Currency.KRW: self.cash},
            prices={
                i: prices[i] for i in tradable.keys() | (target.weights.keys() & prices.keys())
            },
            cost_model=self._cost_model,
            skip_threshold=min(self._skip_threshold * scale, Decimal(1))
            if frozen_value
            else self._skip_threshold,
            kept=kept & tradable.keys(),
        )

    def _apply(
        self, trades: Mapping[Instrument, int], prices: Mapping[Instrument, Decimal]
    ) -> None:
        for instrument, change in trades.items():
            self._marks[instrument] = prices[instrument]
            self._set_holding(instrument, self.holdings.get(instrument, 0) + change)
        if trades:
            self._changed()

    def mark(self, closes: Mapping[Instrument, Decimal]) -> None:
        for instrument in self.holdings.keys() & closes.keys():
            self._marks[instrument] = closes[instrument]
        self._changed()

    def value_of(self, instruments: Collection[Instrument]) -> Decimal:
        return sum((self.holdings[i] * self._marks[i] for i in instruments), Decimal(0))

    def weights(self) -> dict[Instrument, Decimal]:
        context = getcontext()
        key = (context.prec, context.rounding)
        found = self._weights.get(key)
        if found is None:
            equity = self.equity()
            found = {i: quantity * self._marks[i] / equity for i, quantity in self.holdings.items()}
            self._weights[key] = found
        return dict(found)

    def equity(self) -> Decimal:
        # 같은 상태여도 문맥이 다르면 더한 값의 반올림이 다르므로 문맥마다 둔다.
        context = getcontext()
        key = (context.prec, context.rounding)
        found = self._equities.get(key)
        if found is None:
            found = self.cash + self.value_of(self.holdings.keys())
            self._equities[key] = found
        return found

    def _set_holding(self, instrument: Instrument, quantity: int) -> None:
        if quantity:
            self.holdings[instrument] = quantity
        else:
            del self.holdings[instrument]
            del self._marks[instrument]
            self._unsold.pop(instrument, None)
            self._caps.pop(instrument, None)
        self._changed()


def _fit_target(
    target: TargetWeights, opens: Mapping[Instrument, Decimal], scale: Decimal
) -> TargetWeights:
    """살 수 없는 종목의 몫을 현금으로 돌리고, 묶인 보유를 뺀 돈에 맞춰 비중을 다시 센다."""
    weights = {i: weight for i, weight in target.weights.items() if i in opens}
    if scale != 1:
        total = sum(weights.values(), Decimal(0)) * scale
        divisor = max(total, Decimal(1))
        weights = {
            i: (weight * scale / divisor).quantize(_WEIGHT_UNIT, rounding=ROUND_FLOOR)
            for i, weight in weights.items()
        }
    cash = 1 - sum(weights.values(), Decimal(0))
    return TargetWeights(as_of=target.as_of, weights=weights, cash={Currency.KRW: cash})


def _require_day_quotes(
    day: date | None, quotes: Mapping[Instrument, DailyQuote] | None
) -> tuple[date, Mapping[Instrument, DailyQuote]]:
    if day is None or quotes is None:
        raise ValueError("a fill model other than open needs the day and its quotes")
    return day, quotes


def _require_fill(fill: object) -> None:
    if not isinstance(fill, FillModel):
        raise TypeError(f"fill must be FillModel, got {type(fill).__name__}")


def _require_strategy(strategy: object) -> None:
    if not isinstance(strategy, Strategy | HoldingStrategy):
        raise TypeError(
            f"strategy must be Strategy or HoldingStrategy, got {type(strategy).__name__}"
        )


def _trades_after(strategy: AnyStrategy, market: PastMarketData) -> bool:
    answer = strategy.trades_after(market)
    if not isinstance(answer, bool):
        raise TypeError(f"trades_after must return bool, got {type(answer).__name__}")
    return answer


def _decide(
    strategy: Strategy, market: PastMarketData, allowed: frozenset[Instrument] | None
) -> TargetWeights:
    target = strategy.decide(market)
    if not isinstance(target, TargetWeights):
        raise TypeError(f"decide must return TargetWeights, got {type(target).__name__}")
    _check_target(target, market, allowed)
    return target


def _check_target(
    target: TargetWeights, market: PastMarketData, allowed: frozenset[Instrument] | None
) -> None:
    if target.as_of != market.as_of:
        raise ValueError(f"target as_of must be {market.as_of}, got {target.as_of}")
    if any(weight > 0 for currency, weight in target.cash.items() if currency is not Currency.KRW):
        raise ValueError("target cash must be KRW only")
    for instrument, weight in target.weights.items():
        if weight == 0:
            continue
        if instrument.currency is not Currency.KRW or instrument.asset_class.is_derivative:
            raise ValueError(f"{instrument.symbol} is not a KRW stock or ETF")
        if allowed is not None and instrument not in allowed:
            raise ValueError(f"{instrument.symbol} is outside the universe")


def _record(
    day: date,
    portfolio: _Portfolio,
    traded: Mapping[Instrument, int],
    prices: Mapping[Instrument, Decimal],
    index_value: Decimal,
) -> DailyRecord:
    amounts = [quantity * prices[instrument] for instrument, quantity in traded.items()]
    return DailyRecord(
        day=day,
        equity=portfolio.equity(),
        cash=portfolio.cash,
        buy_amount=sum((amount for amount in amounts if amount > 0), Decimal(0)),
        sell_amount=-sum((amount for amount in amounts if amount < 0), Decimal(0)),
        weights=portfolio.weights(),
        index_value=index_value,
    )


def _days_with_previous(trading_days: Sequence[date], start: date, end: date) -> Sequence[date]:
    """기간의 거래일 앞에 바로 전 거래일 하나를 붙여 돌려준다."""
    if require_day(start, "start") > end:
        raise ValueError(f"start {start} must not be after end {end}")
    first = bisect_left(trading_days, start)
    if first == len(trading_days):
        raise ValueError(f"no trading day from {start} to {end}")
    if first == 0:
        raise ValueError(f"a trading day before {start} is required for the first decision")
    return trading_days[first - 1 :]


def _require_universe(universe: object) -> frozenset[Instrument]:
    if not isinstance(universe, Collection) or isinstance(universe, str):
        raise TypeError(f"universe must be a collection, got {type(universe).__name__}")
    for instrument in universe:
        if not isinstance(instrument, Instrument):
            raise TypeError(f"universe must hold Instrument, got {type(instrument).__name__}")
    if not universe:
        raise ValueError("universe must not be empty")
    return frozenset(universe)


def _multiply(fraction: Fraction, amount: Decimal) -> Decimal:
    return amount * fraction.numerator / fraction.denominator
