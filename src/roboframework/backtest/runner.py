"""목표 비중을 날마다 다음 거래일 시가로 체결해 보는 일 단위 백테스트.

@doc: knowledge/semantic/design/Backtest.md#5-일-단위-실행기
"""

import abc
from bisect import bisect_left
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal, localcontext
from fractions import Fraction
from itertools import pairwise
from types import MappingProxyType

from roboframework.allocation import Allocation, CostModel, allocate
from roboframework.market import Currency, Instrument, require_decimal
from roboframework.models import TargetWeights

from .market_data import DailyMarketData, DailyQuote, PastMarketData, require_day
from .metrics import DailyRecord, PerformanceMetrics, compute_metrics, require_annualization

_PRECISION = 60
_WEIGHT_UNIT = Decimal("1e-20")
_DEFAULT_SKIP_THRESHOLD = Decimal("0.005")
_DEFAULT_ANNUALIZATION = 252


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
    halted: Mapping[date, frozenset[Instrument]]
    holdings: Mapping[Instrument, int]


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
    strategy: Strategy,
    start: date,
    end: date,
    initial_cash: Decimal,
    cost_model: CostModel,
    universe: Collection[Instrument] | None = None,
    skip_threshold: Decimal = _DEFAULT_SKIP_THRESHOLD,
    annualization: int = _DEFAULT_ANNUALIZATION,
) -> BacktestResult:
    """기간의 거래일마다 결정하고 체결해 결과와 지표를 낸다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """
    if not isinstance(strategy, Strategy):
        raise TypeError(f"strategy must be Strategy, got {type(strategy).__name__}")
    require_run_settings(initial_cash, cost_model, skip_threshold, annualization)
    allowed = None if universe is None else _require_universe(universe)
    visible = PastMarketData(data, require_day(end, "end"))
    if allowed is not None:
        visible = PastMarketData(_UniverseMarketData(visible, allowed), end)
    days = _days_with_previous(visible.trading_days(), start, end)

    portfolio = _Portfolio(initial_cash, cost_model, skip_threshold)
    records: list[DailyRecord] = []
    trades: dict[date, Mapping[Instrument, int]] = {}
    halted: dict[date, frozenset[Instrument]] = {}
    for previous, day in pairwise(days):
        past = PastMarketData(visible, previous)
        # 첫날에는 늘 매매한다. 아니면 다음에 매매하는 날까지 현금만 들고 있게 된다.
        is_trading = not records or _trades_after(strategy, past)
        target = _decide(strategy, past, allowed) if is_trading else None
        quotes = visible.quotes(day)
        with localcontext() as context:
            context.prec = _PRECISION
            portfolio.apply_share_factors(quotes)
            bars = {i: quote.bar for i, quote in quotes.items() if quote.bar is not None}
            opens = {instrument: bar.open for instrument, bar in bars.items()}
            traded = {} if target is None else portfolio.rebalance(target, opens)
            if traded:
                trades[day] = MappingProxyType(traded)
            portfolio.mark({instrument: bar.close for instrument, bar in bars.items()})
            without_price = frozenset(portfolio.holdings.keys() - bars.keys())
            if without_price:
                halted[day] = without_price
            records.append(_record(day, portfolio, traded, opens, visible.index_close(day)))
    initial_index = visible.index_close(days[0])
    return BacktestResult(
        records=tuple(records),
        initial_equity=initial_cash,
        initial_index=initial_index,
        metrics=compute_metrics(
            records,
            initial_equity=initial_cash,
            initial_index=initial_index,
            annualization=annualization,
        ),
        trades=MappingProxyType(trades),
        total_cost=portfolio.total_cost,
        halted=MappingProxyType(halted),
        holdings=MappingProxyType(dict(portfolio.holdings)),
    )


def check_universe(
    *,
    data: DailyMarketData,
    strategy: Strategy,
    universe: Collection[Instrument],
    start: date,
    end: date,
    initial_cash: Decimal,
    cost_model: CostModel,
    skip_threshold: Decimal = _DEFAULT_SKIP_THRESHOLD,
    annualization: int = _DEFAULT_ANNUALIZATION,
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

    def index_close(self, day: date) -> Decimal:
        return self._source.index_close(day)

    def risk_free_rate(self, day: date) -> Decimal:
        return self._source.risk_free_rate(day)


class _Portfolio:
    """현금과 보유, 종목별 마지막 평가 가격을 이어 간다."""

    def __init__(self, cash: Decimal, cost_model: CostModel, skip_threshold: Decimal) -> None:
        self.cash = cash
        self.holdings: dict[Instrument, int] = {}
        self.total_cost = Decimal(0)
        self._marks: dict[Instrument, Decimal] = {}
        self._cost_model = cost_model
        self._skip_threshold = skip_threshold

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
            self._set_holding(instrument, whole)

    def rebalance(
        self, target: TargetWeights, opens: Mapping[Instrument, Decimal]
    ) -> dict[Instrument, int]:
        tradable = {i: quantity for i, quantity in self.holdings.items() if i in opens}
        frozen_value = self.value_of(self.holdings.keys() - tradable.keys())
        budget = self.cash + sum((q * opens[i] for i, q in tradable.items()), Decimal(0))
        if budget <= 0:
            return {}
        scale = (budget + frozen_value) / budget
        allocation: Allocation = allocate(
            target=_fit_target(target, opens, scale),
            holdings=tradable,
            cash={Currency.KRW: self.cash},
            prices={i: opens[i] for i in tradable.keys() | (target.weights.keys() & opens.keys())},
            cost_model=self._cost_model,
            skip_threshold=min(self._skip_threshold * scale, Decimal(1))
            if frozen_value
            else self._skip_threshold,
        )
        self.cash = allocation.cash[Currency.KRW]
        self.total_cost += allocation.total_cost
        for instrument, change in allocation.trades.items():
            self._marks[instrument] = opens[instrument]
            self._set_holding(instrument, self.holdings.get(instrument, 0) + change)
        return dict(allocation.trades)

    def mark(self, closes: Mapping[Instrument, Decimal]) -> None:
        for instrument in self.holdings.keys() & closes.keys():
            self._marks[instrument] = closes[instrument]

    def value_of(self, instruments: Collection[Instrument]) -> Decimal:
        return sum((self.holdings[i] * self._marks[i] for i in instruments), Decimal(0))

    def weights(self) -> dict[Instrument, Decimal]:
        equity = self.equity()
        return {i: quantity * self._marks[i] / equity for i, quantity in self.holdings.items()}

    def equity(self) -> Decimal:
        return self.cash + self.value_of(self.holdings.keys())

    def _set_holding(self, instrument: Instrument, quantity: int) -> None:
        if quantity:
            self.holdings[instrument] = quantity
        else:
            del self.holdings[instrument]
            del self._marks[instrument]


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


def _trades_after(strategy: Strategy, market: PastMarketData) -> bool:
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
    return target


def _record(
    day: date,
    portfolio: _Portfolio,
    traded: Mapping[Instrument, int],
    opens: Mapping[Instrument, Decimal],
    index_value: Decimal,
) -> DailyRecord:
    amounts = [quantity * opens[instrument] for instrument, quantity in traded.items()]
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
