"""여러 포트폴리오를 한 계좌에서 함께 굴리는 백테스트(운용 층), 명세 역사, 결정 시점에서 다시 돌리기.

@doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
"""

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_FLOOR, Decimal, localcontext
from itertools import pairwise
from types import MappingProxyType
from typing import Any

from roboframework.allocation import CostModel
from roboframework.market import Currency, Instrument
from roboframework.models import TargetWeights, TradeCosts

from .market_data import PastMarketData
from .portfolio_report import daily_risk_free, make_daily_lines, make_report
from .price_limits import find_locked
from .runner import (
    AnyStrategy,
    BacktestResult,
    _Decided,
    _days_with_previous,
    _merge,
    _OpenMarket,
    _Portfolio,
    _Run,
    _split_cash,
    require_run_settings,
)

_PRECISION = 60
_SHARE_UNIT = Decimal("0.000001")
_WEIGHT_UNIT = Decimal("1e-20")
DEFAULT_REBALANCE_DAYS = 5
DEFAULT_SETTINGS_DAYS = 20
DEFAULT_RISK_AVERSION = 2.0

type Settings = Mapping[str, str | float]


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioSpec:
    """함께 굴릴 포트폴리오 하나: 이름, 하이퍼파라미터 값으로 몫들의 전략을 만드는 함수, 처음 값.

    `report`는 명세를 만들 때 넘길 값(make_report의 recipe, trial_count 등)이고, `model_days`는
    예측한 날마다 그 예측을 낸 모델의 학습 마지막 날, `answer_days`는 정답까지의 날 A다. 둘로
    배우지 않은 날의 줄만 명세에 쓴다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    name: str
    make: Callable[[Settings], Sequence[AnyStrategy]]
    settings: Settings = field(default_factory=dict)
    report: Mapping[str, Any] = field(default_factory=dict)
    model_days: Mapping[date, date] | None = None
    answer_days: int = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioView:
    """운용 규칙이 보는 포트폴리오 하나: 그날의 명세, 맡긴 비중, 지금 하이퍼파라미터 값.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    report: Mapping[str, Any] | None
    weight: Decimal
    settings: Settings
    settings_locked_days: int


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationState:
    """결정 시점(t일 장 마감)의 상태. 운용 규칙의 입력(AllocationInputs)을 만드는 재료다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    day: date
    portfolios: Mapping[str, PortfolioView]
    cash: Decimal
    risk_free: float
    costs: TradeCosts | None


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountLine:
    """계좌의 하루: 수익률, 실제 비용, 반대 매매를 지우기 전의 비용, 아낀 비용, 맡긴 비중, 보상.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    day: date
    equity: Decimal
    daily_return: float
    risk_free: float
    reward: float
    cost: Decimal
    cost_before_netting: Decimal
    saved_cost: Decimal
    weights: Mapping[str, Decimal]
    cash_weight: Decimal
    decided: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationResult:
    """함께 굴린 결과: 계좌의 백테스트와 줄, 포트폴리오마다의 모의 계좌 결과와 줄, 결정 시점의 상태.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    account: BacktestResult
    lines: tuple[AccountLine, ...]
    portfolios: Mapping[str, BacktestResult]
    portfolio_lines: Mapping[str, tuple[Mapping[str, Any], ...]]
    histories: Mapping[str, tuple[Mapping[str, Any], ...]]
    snapshots: tuple["Snapshot", ...]


type Decide = Callable[[AllocationState], Any]


class Snapshot:
    """결정 시점에 저장한 상태. replay로 여러 배분안을 다음 결정까지 다시 돌린다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    def __init__(self, engine: "_Engine", position: int, state: AllocationState) -> None:
        self._engine = engine
        self.position = position
        self.state = state
        self._portfolios = {
            name: [_copy_run(run) for run in runs] for name, runs in engine.runs.items()
        }
        self._account = _copy_run(engine.account)
        self._weights = dict(engine.weights)
        self._settings = {name: dict(values) for name, values in engine.settings.items()}
        self._changed = dict(engine.changed_on)

    @property
    def day(self) -> date:
        """결정한 날(그날 장 마감)."""
        return self.state.day

    def replay(self, choice: Any) -> float:
        """이 상태에서 배분안 하나로 다음 결정 시점까지 다시 돌린 보상의 합. 원래 결과는 그대로다."""
        engine = self._engine.copy_for_replay(
            {name: [_copy_run(run) for run in runs] for name, runs in self._portfolios.items()},
            _copy_run(self._account),
            self._weights,
            self._settings,
            self._changed,
        )
        stop = min(self.position + engine.rebalance_days, len(engine.days) - 1)
        lines = engine.run_days(self.position, stop, first_choice=choice)
        return math.fsum(line.reward for line in lines)


def run_allocation(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    decide: Decide,
    start: date,
    end: date,
    initial_cash: Decimal,
    cost_model: CostModel,
    costs: TradeCosts | None = None,
    skip_threshold: Decimal = Decimal("0.005"),
    annualization: int = 252,
    rebalance_days: int = DEFAULT_REBALANCE_DAYS,
    settings_days: int = DEFAULT_SETTINGS_DAYS,
    risk_aversion: float = DEFAULT_RISK_AVERSION,
    benchmark: Mapping[date, float] | None = None,
    keep_snapshots: bool = False,
    keep_history: bool = True,
) -> AllocationResult:
    """포트폴리오들을 한 계좌에서 함께 굴린다. 결정 시점마다 decide가 맡길 비중과 하이퍼파라미터를 낸다.

    데이터는 열린 구간까지만 보이는 PastMarketData여야 한다(홀드아웃의 줄을 만들지 않는다).

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    if not isinstance(data, PastMarketData):
        raise TypeError("data must be PastMarketData that ends before the holdout")
    if not portfolios:
        raise ValueError("portfolios must not be empty")
    names = [spec.name for spec in portfolios]
    if len(set(names)) != len(names):
        raise ValueError(f"portfolio names must not repeat, got {names}")
    require_run_settings(initial_cash, cost_model, skip_threshold, annualization)
    for value, name in ((rebalance_days, "rebalance_days"), (settings_days, "settings_days")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer, got {value!r}")
    engine = _Engine(
        data=data,
        specs=portfolios,
        decide=decide,
        days=list(_days_with_previous(data.trading_days(), start, end)),
        initial_cash=initial_cash,
        cost_model=cost_model,
        costs=costs,
        skip_threshold=skip_threshold,
        annualization=annualization,
        rebalance_days=rebalance_days,
        settings_days=settings_days,
        risk_aversion=risk_aversion,
        benchmark=benchmark or {},
        keep_snapshots=keep_snapshots,
    )
    lines = engine.run_days(0, len(engine.days) - 1)
    return engine.result(lines, keep_history=keep_history)


def report_history(
    lines: Sequence[Mapping[str, Any]],
    *,
    trading_days: Sequence[date],
    answer_days: int,
    report: Mapping[str, Any],
    benchmark: Mapping[date, float],
    annualization: int,
) -> tuple[dict[str, Any], ...]:
    """날마다 그날까지의 줄로 다시 만든 명세. 배우지 않은 날의 줄만 쓴다.

    줄의 training_end에서 정답까지의 날(answer_days)이 지나기 전의 줄은 모델이 배운 기간의
    성적이라 빼고, 그런 날에는 명세를 만들지 않는다. `report`는 make_report의 나머지 인자다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    positions = {day: number for number, day in enumerate(trading_days)}
    usable = [line for line in lines if _unlearned(line, positions, answer_days)]
    history = []
    for count in range(1, len(usable) + 1):
        history.append(
            make_report(usable[:count], benchmark=benchmark, annualization=annualization, **report)
        )
    return tuple(history)


def _unlearned(line: Mapping[str, Any], positions: Mapping[date, int], answer_days: int) -> bool:
    end = line.get("training_end")
    if end is None:
        return True
    day = date.fromisoformat(str(line["day"]))
    trained = positions.get(date.fromisoformat(str(end)))
    return trained is not None and trained + answer_days <= positions[day]


class _Engine:
    """함께 굴리는 일의 상태와 하루씩 앞으로 보내는 일."""

    def __init__(self, **values: Any) -> None:
        self.data: PastMarketData = values["data"]
        self.specs: Sequence[PortfolioSpec] = values["specs"]
        self.decide: Decide = values["decide"]
        self.days: list[date] = values["days"]
        self.cost_model: CostModel = values["cost_model"]
        self.costs: TradeCosts | None = values["costs"]
        self.skip_threshold: Decimal = values["skip_threshold"]
        self.annualization: int = values["annualization"]
        self.rebalance_days: int = values["rebalance_days"]
        self.settings_days: int = values["settings_days"]
        self.risk_aversion: float = values["risk_aversion"]
        self.benchmark: Mapping[date, float] = values["benchmark"]
        self.keep_snapshots: bool = values["keep_snapshots"]
        self.initial_cash: Decimal = values["initial_cash"]
        self.markets: dict[date, _OpenMarket] = {}
        self.indexes: dict[date, Decimal] = {}
        self.settings = {spec.name: dict(spec.settings) for spec in self.specs}
        self.changed_on: dict[str, int] = {}
        self.runs: dict[str, list[_Run]] = {}
        for spec in self.specs:
            strategies = list(spec.make(spec.settings))
            self.runs[spec.name] = [
                _Run(strategy, _Portfolio(cash, self.cost_model, self.skip_threshold), None)
                for strategy, cash in zip(
                    strategies, _split_cash(self.initial_cash, len(strategies)), strict=True
                )
            ]
        self.account = _Run(_NoStrategy(), _Portfolio(self.initial_cash, self.cost_model, self.skip_threshold), None)
        # 처음에는 모두 현금이다. 첫 결정이 비중을 정한다.
        self.weights: dict[str, Decimal] = {spec.name: Decimal(0) for spec in self.specs}
        self.snapshots: list[Snapshot] = []
        self.settings_by_day: dict[str, dict[date, dict]] = {spec.name: {} for spec in self.specs}

    def copy_for_replay(self, runs, account, weights, settings, changed) -> "_Engine":  # type: ignore[no-untyped-def]
        clone = object.__new__(_Engine)
        clone.__dict__.update(self.__dict__)
        clone.runs = runs
        clone.account = account
        clone.weights = dict(weights)
        clone.settings = {name: dict(values) for name, values in settings.items()}
        clone.changed_on = dict(changed)
        clone.keep_snapshots = False
        clone.snapshots = []
        clone.settings_by_day = {name: {} for name in self.settings_by_day}
        return clone

    def run_days(self, first: int, stop: int, *, first_choice: Any = None) -> list[AccountLine]:
        """번호 first의 날 장 마감에 결정해 stop의 날까지 굴린다."""
        lines = []
        for position in range(first, stop):
            previous, day = self.days[position], self.days[position + 1]
            past = PastMarketData(self.data, previous)
            decided = False
            if first_choice is not None:
                # 다시 돌릴 때는 처음 날에만 받은 배분안으로 정하고 그 뒤로는 정하지 않는다.
                if position == first:
                    self._apply(first_choice, position)
                    decided = True
            elif position == 0 or position % self.rebalance_days == 0:
                state = self._state(position, past)
                if self.keep_snapshots:
                    self.snapshots.append(Snapshot(self, position, state))
                self._apply(self.decide(state), position)
                decided = True
            lines.append(self._step(past, previous, day, decided))
        return lines

    def _state(self, position: int, past: PastMarketData) -> AllocationState:
        day = self.days[position]
        views = {}
        for spec in self.specs:
            report = None
            records = [record for run in self.runs[spec.name] for record in run._records]
            if records:
                positions = {item: number for number, item in enumerate(past.trading_days())}
                lines = [
                    line
                    for line in self._lines(spec.name, past)
                    if _unlearned(line, positions, spec.answer_days)
                ]
                if lines:
                    report = make_report(
                        lines,
                        benchmark=self.benchmark,
                        annualization=self.annualization,
                        **_report_options(spec),
                    )
            locked = 0
            if spec.name in self.changed_on:
                locked = max(0, self.settings_days - (position - self.changed_on[spec.name]))
            views[spec.name] = PortfolioView(
                report=report,
                weight=self.weights[spec.name],
                settings=MappingProxyType(dict(self.settings[spec.name])),
                settings_locked_days=locked,
            )
        cash = 1 - sum(self.weights.values(), Decimal(0))
        return AllocationState(
            day=day,
            portfolios=MappingProxyType(views),
            cash=cash,
            risk_free=daily_risk_free(past.risk_free_rate(day)),
            costs=self.costs,
        )

    def _apply(self, choice: Any, position: int) -> None:
        weights = {name: Decimal(choice.weights.get(name, 0)) for name in self.weights}
        if any(weight < 0 for weight in weights.values()):
            raise ValueError("allocation weights must not be negative")
        if sum(weights.values(), Decimal(0)) + Decimal(choice.cash) != 1:
            raise ValueError("allocation weights and cash must add up to exactly 1")
        self.weights = weights
        for name, values in dict(getattr(choice, "settings", {}) or {}).items():
            if name not in self.settings:
                raise ValueError(f"unknown portfolio {name!r}")
            new = {**self.settings[name], **dict(values)}
            if new == self.settings[name]:
                continue
            # 하이퍼파라미터는 포트폴리오마다 settings_days에 한 번까지만 바꾼다.
            last = self.changed_on.get(name)
            if last is not None and position - last < self.settings_days:
                continue
            spec = next(item for item in self.specs if item.name == name)
            strategies = list(spec.make(new))
            for run, strategy in zip(self.runs[name], strategies, strict=True):
                run._strategy = strategy
            self.settings[name] = new
            self.changed_on[name] = position

    def _market(self, previous: date, day: date) -> _OpenMarket:
        if day not in self.markets:
            quotes = self.data.quotes(day)
            before = self.data.quotes(previous)
            bars = {i: quote.bar for i, quote in quotes.items() if quote.bar is not None}
            self.markets[day] = _OpenMarket(
                quotes,
                {i: bar.open for i, bar in bars.items()},
                {i: bar.close for i, bar in bars.items()},
                find_locked(quotes, before),
            )
            self.indexes[day] = self.data.index_close(day)
        return self.markets[day]

    def _step(self, past: PastMarketData, previous: date, day: date, allocated: bool) -> AccountLine:
        market = self._market(previous, day)
        index_value = self.indexes[day]
        account_before = self.account._portfolio.equity()
        targets = {}
        for name, runs in self.runs.items():
            equity_before = _equity(runs)
            paid = sum((run._portfolio.total_cost for run in runs), Decimal(0))
            decisions = [run.decide(past) for run in runs]
            target = _portfolio_target(runs, decisions)
            for run, decision in zip(runs, decisions, strict=True):
                run.trade(day, decision, market, index_value)
            self.settings_by_day[name][day] = dict(self.settings[name])
            cost = sum((run._portfolio.total_cost for run in runs), Decimal(0)) - paid
            targets[name] = _Target(
                weights=target[0], kept=target[1], trades=target[2], cost=cost, equity=equity_before
            )
        decided = None
        if allocated or any(item.trades for item in targets.values()):
            decided = _combine(targets, self.weights, past.as_of)
        paid = self.account._portfolio.total_cost
        self.account.trade(day, decided, market, index_value)
        cost = self.account._portfolio.total_cost - paid
        with localcontext() as context:
            context.prec = _PRECISION
            # 포트폴리오마다의 모의 계좌의 비용을 맡긴 금액에 맞춰 더한 것이 지우기 전의 비용이다.
            before_netting = sum(
                (
                    self.weights[name] * account_before * item.cost / item.equity
                    for name, item in targets.items()
                    if item.equity > 0
                ),
                Decimal(0),
            )
            # 맡긴 금액은 다음 결정까지 그대로 두므로 비중이 포트폴리오의 수익률대로 움직인다.
            grown = {
                name: self.weights[name] * _equity(self.runs[name]) / item.equity
                if item.equity > 0
                else Decimal(0)
                for name, item in targets.items()
            }
            cash_weight = 1 - sum(self.weights.values(), Decimal(0))
            total = sum(grown.values(), cash_weight)
            self.weights = {
                name: (value / total).quantize(_WEIGHT_UNIT, rounding=ROUND_FLOOR)
                for name, value in grown.items()
            }
        equity = self.account._portfolio.equity()
        daily_return = float(equity / account_before - 1)
        risk_free = daily_risk_free(self.data.risk_free_rate(day))
        excess = daily_return - risk_free
        return AccountLine(
            day=day,
            equity=equity,
            daily_return=daily_return,
            risk_free=risk_free,
            reward=excess - self.risk_aversion / 2 * excess * excess,
            cost=cost,
            cost_before_netting=before_netting,
            saved_cost=before_netting - cost,
            weights=MappingProxyType(dict(self.weights)),
            cash_weight=1 - sum(self.weights.values(), Decimal(0)),
            decided=allocated,
        )

    def _lines(self, name: str, past: PastMarketData) -> tuple[Mapping[str, Any], ...]:
        result = self._portfolio_result(name)
        spec = next(item for item in self.specs if item.name == name)
        lines = make_daily_lines(result, data=past, settings={}, model_days=spec.model_days)
        return tuple(
            {**line, "settings": self.settings_by_day[name].get(date.fromisoformat(line["day"]), {})}
            for line in lines
        )

    def _portfolio_result(self, name: str) -> BacktestResult:
        runs = self.runs[name]
        initial_index = self.data.index_close(self.days[0])
        results = [run.finish(initial_index, self.annualization) for run in runs]
        return results[0] if len(results) == 1 else _merge(results, self.annualization)

    def result(self, lines: Sequence[AccountLine], *, keep_history: bool) -> AllocationResult:
        last = PastMarketData(self.data, self.days[-1])
        portfolios = {spec.name: self._portfolio_result(spec.name) for spec in self.specs}
        portfolio_lines = {spec.name: self._lines(spec.name, last) for spec in self.specs}
        histories = {}
        if keep_history:
            histories = {
                spec.name: report_history(
                    portfolio_lines[spec.name],
                    trading_days=last.trading_days(),
                    answer_days=spec.answer_days,
                    report=_report_options(spec),
                    benchmark=self.benchmark,
                    annualization=self.annualization,
                )
                for spec in self.specs
            }
        return AllocationResult(
            account=self.account.finish(self.data.index_close(self.days[0]), self.annualization),
            lines=tuple(lines),
            portfolios=MappingProxyType(portfolios),
            portfolio_lines=MappingProxyType(portfolio_lines),
            histories=MappingProxyType(histories),
            snapshots=tuple(self.snapshots),
        )


class _NoStrategy:
    """계좌는 스스로 결정하지 않는다. 목표는 포트폴리오들을 합쳐 넣는다."""


def _report_options(spec: PortfolioSpec) -> dict[str, Any]:
    options = {"recipe": {"strategy": spec.name, "horizon_days": 1}, "trial_count": 0}
    options.update(spec.report)
    return options


def _equity(runs: Sequence[_Run]) -> Decimal:
    return sum((run._portfolio.equity() for run in runs), Decimal(0))


def _portfolio_target(
    runs: Sequence[_Run], decisions: Sequence[_Decided | None]
) -> tuple[dict[Instrument, Decimal], set[Instrument], bool]:
    """포트폴리오 하나의 목표(몫마다의 목표를 몫의 크기로 합침)와 그대로 둘 종목, 오늘 매매하는지."""
    total = _equity(runs)
    weights: dict[Instrument, Decimal] = {}
    kept: set[Instrument] = set()
    moved: set[Instrument] = set()
    with localcontext() as context:
        context.prec = _PRECISION
        for run, decision in zip(runs, decisions, strict=True):
            share = run._portfolio.equity() / total if total > 0 else Decimal(0)
            if decision is None:
                # 오늘 고르지 않는 몫은 지금 보유를 그대로 둔다.
                for instrument, weight in run._portfolio.weights().items():
                    weights[instrument] = weights.get(instrument, Decimal(0)) + share * weight
                    kept.add(instrument)
                continue
            for instrument, weight in decision.target.weights.items():
                weights[instrument] = weights.get(instrument, Decimal(0)) + share * weight
                if instrument in decision.kept:
                    kept.add(instrument)
                else:
                    moved.add(instrument)
            moved |= set(decision.held) - set(decision.kept) - set(decision.target.weights)
    return weights, kept - moved, any(decision is not None for decision in decisions)


@dataclass(frozen=True, slots=True, kw_only=True)
class _Target:
    """포트폴리오 하나의 그날 목표와 그대로 둘 종목, 매매했는지, 모의 계좌의 비용과 전날 총자산."""

    weights: dict[Instrument, Decimal]
    kept: set[Instrument]
    trades: bool
    cost: Decimal
    equity: Decimal


def _combine(
    targets: Mapping[str, _Target],
    allocated: Mapping[str, Decimal],
    as_of: Any,
) -> _Decided:
    """계좌의 목표 = Σ 맡긴 비중 × 포트폴리오의 목표 + 현금. 모든 포트폴리오가 그대로 두는 종목만 그대로 둔다."""
    weights: dict[Instrument, Decimal] = {}
    kept: set[Instrument] | None = None
    moved: set[Instrument] = set()
    with localcontext() as context:
        context.prec = _PRECISION
        for name, item in targets.items():
            share = allocated.get(name, Decimal(0))
            if share <= 0:
                continue
            for instrument, weight in item.weights.items():
                weights[instrument] = weights.get(instrument, Decimal(0)) + share * weight
            moved |= set(item.weights) - item.kept
            kept = set(item.kept) if kept is None else kept | item.kept
        weights = {
            instrument: weight.quantize(_WEIGHT_UNIT, rounding=ROUND_FLOOR)
            for instrument, weight in weights.items()
            if weight > 0
        }
    cash = 1 - sum(weights.values(), Decimal(0))
    return _Decided(
        target=TargetWeights(as_of=as_of, weights=weights, cash={Currency.KRW: cash}),
        kept=frozenset((kept or set()) - moved),
    )


def _copy_run(run: _Run) -> _Run:
    """전략은 함께 쓰고 계좌만 따로 복사한다. 기록은 복사하지 않고 마지막 줄 하나만 둔다."""
    portfolio = run._portfolio
    copied = _Portfolio(portfolio.cash, portfolio._cost_model, portfolio._skip_threshold)
    copied.holdings = dict(portfolio.holdings)
    copied.total_cost = portfolio.total_cost
    copied._marks = dict(portfolio._marks)
    copied._unsold = dict(portfolio._unsold)
    clone = _Run(run._strategy, copied, run._allowed)
    clone._moving = run._moving
    clone._initial_equity = run._initial_equity
    clone._records = list(run._records[-1:])
    return clone


def equal_choice(state: AllocationState, *, cash: Decimal = Decimal(0)) -> Any:
    """비중을 고르게 나눈 배분안(설계 11.3의 EqualWeightRule과 같은 몫). 시험과 시간 재기에 쓴다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    names = list(state.portfolios)
    share = ((1 - cash) / len(names)).quantize(_SHARE_UNIT, rounding=ROUND_FLOOR)
    return _Choice(
        weights=MappingProxyType(dict.fromkeys(names, share)),
        cash=1 - share * len(names),
        settings=MappingProxyType({}),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class _Choice:
    weights: Mapping[str, Decimal]
    cash: Decimal
    settings: Mapping[str, Settings]


def make_choice(
    weights: Mapping[str, Decimal], *, settings: Mapping[str, Settings] | None = None
) -> Any:
    """배분안 하나. 비중을 소수 여섯째 자리에서 내리고 남는 몫은 현금이다(설계 11.2).

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    floored = {name: Decimal(value).quantize(_SHARE_UNIT, rounding=ROUND_FLOOR) for name, value in weights.items()}
    return _Choice(
        weights=MappingProxyType(floored),
        cash=1 - sum(floored.values(), Decimal(0)),
        settings=MappingProxyType(dict(settings or {})),
    )

