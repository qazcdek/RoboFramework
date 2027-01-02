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

from roboframework.allocation import (
    CostModel,
    KisCostModel,
    RateCostModel,
    ZeroCostModel,
)
from roboframework.market import Currency, Instrument
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationRule,
    Hyperparameter,
    PortfolioInput,
    TargetWeights,
    TradeCosts,
)

from .allocation_state import (
    DEFAULT_MARKET_INDEX,
    measure_market_state,
    measure_surprise,
)
from .fills import OPEN_FILL, FillModel
from .market_data import PastMarketData
from .model_strategy import PortfolioModelStrategy
from .portfolio_report import (
    _block_error,
    RunningReport,
    daily_risk_free,
    instrument_key,
    make_line,
)
from .price_limits import find_locked
from .runner import (
    AnyStrategy,
    BacktestResult,
    _days_with_previous,
    _Decided,
    _Listings,
    _merge,
    _merge_records,
    _OpenMarket,
    _Portfolio,
    _Run,
    _split_cash,
    require_run_settings,
)

_PRECISION = 60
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
    배우지 않은 날의 줄만 명세에 쓴다. `hyperparameters`는 전략이 밝힌 하이퍼파라미터이고 None이면
    처음 만든 전략에서 읽는다. `predictions`는 예측한 날마다의 종목별 예측이고, 주면 결정 시점의
    명세에 전망이 들고 놀람을 잰다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    name: str
    make: Callable[[Settings], Sequence[AnyStrategy]]
    settings: Settings = field(default_factory=dict)
    report: Mapping[str, Any] = field(default_factory=dict)
    model_days: Mapping[date, date] | None = None
    answer_days: int = 1
    hyperparameters: tuple[Hyperparameter, ...] | None = None
    predictions: Mapping[date, Mapping[Instrument, float]] | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class DecisionRecord:
    """결정 시점 하나: 결정한 날(그날 장 마감), 운용 규칙에 준 입력과 받은 결정.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    day: date
    inputs: AllocationInputs
    decision: AllocationDecision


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
    # watch로 고른 포트폴리오의 (바란 금액, 사지 못한 금액). 고르지 않았거나 배분하지 않은 날은 None이다.
    watched: tuple[Decimal, Decimal] | None = None


@dataclass(slots=True)
class DecisionClock:
    """운용 규칙에 지금 결정하는 날을 알리는 시계. 실행기가 입력을 만들 때마다 날을 고친다.

    `AllocationInputs`에는 날짜가 없으므로, 날을 세는 규칙(탐색 자리)만 이것을 읽는다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    day: date | None = None

    def today(self) -> date:
        """지금 결정하는 날. 아직 정하지 않았으면 ValueError."""
        if self.day is None:
            raise ValueError("the clock has no decision day yet")
        return self.day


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
    decisions: tuple[DecisionRecord, ...]
    snapshots: tuple["Snapshot", ...]


class Snapshot:
    """결정 시점에 저장한 상태. replay로 여러 배분안을 다음 결정까지 다시 돌린다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    def __init__(self, engine: "_Engine", position: int, inputs: AllocationInputs) -> None:
        self._engine = engine
        self.position = position
        self.day = engine.days[position]
        self.inputs = inputs
        self._portfolios = {
            name: [_copy_run(run) for run in runs] for name, runs in engine.runs.items()
        }
        self._account = _copy_run(engine.account)
        self._weights = dict(engine.weights)
        self._settings = {name: dict(values) for name, values in engine.settings.items()}
        self._changed = dict(engine.changed_on)
        self._target = engine.account_target

    def replay(self, decision: AllocationDecision) -> float:
        """이 상태에서 결정 하나로 다음 결정 시점까지 다시 돌린 보상의 합. 원래 결과는 그대로다."""
        return self.rollout(decision).reward

    def rollout(
        self,
        decision: AllocationDecision,
        *,
        days: int | None = None,
        discount: float = 1.0,
        follow: AllocationRule | None = None,
    ) -> "Rollout":
        """결정 하나로 days거래일(없으면 다음 결정 시점까지) 이어 굴린 할인 보상과 날마다의 값.

        사이의 결정 시점에는 follow가 정한다(없으면 처음 결정을 그대로 둔다). 계좌의 마지막 날을 넘지 않는다.

        @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
        """
        if not isinstance(decision, AllocationDecision):
            raise TypeError(f"decision must be AllocationDecision, got {type(decision).__name__}")
        if days is not None and (isinstance(days, bool) or not isinstance(days, int) or days < 1):
            raise ValueError(f"days must be a positive integer, got {days!r}")
        if isinstance(discount, bool) or not isinstance(discount, int | float) or not 0 < discount <= 1:
            raise ValueError(f"discount must be in (0, 1], got {discount!r}")
        if follow is not None and not isinstance(follow, AllocationRule):
            raise TypeError(f"follow must be AllocationRule, got {type(follow).__name__}")
        engine = self._engine.copy_for_replay(
            {name: [_copy_run(run) for run in runs] for name, runs in self._portfolios.items()},
            _copy_run(self._account),
            self._weights,
            self._settings,
            self._changed,
        )
        engine.account_target = self._target
        span = engine.rebalance_days if days is None else days
        stop = min(self.position + span, len(engine.days) - 1)
        shares: list[float] = []
        lines = engine.run_days(
            self.position, stop, first_decision=decision, follow=None if days is None else follow, shares=shares
        )
        rewards = tuple(line.reward for line in lines)
        if discount == 1:
            reward = math.fsum(rewards)
        else:
            reward = math.fsum(discount**number * value for number, value in enumerate(rewards))
        returns = []
        for previous, day in pairwise([engine.days[self.position], *(line.day for line in lines)]):
            before = engine.data.index_close(previous)
            returns.append(float(engine.data.index_close(day) / before - 1) if before > 0 else 0.0)
        return Rollout(
            reward=reward,
            discount=float(discount),
            days=tuple(line.day for line in lines),
            rewards=rewards,
            stock_shares=tuple(shares),
            market_returns=tuple(returns),
            risk_free=tuple(line.risk_free for line in lines),
            cash=float(decision.cash),
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class Rollout:
    """결정 하나로 이어 굴린 결과: 할인한 보상과 날마다의 보상, 계좌의 종목 비중(시가의 매매 뒤), 지수 수익률,
    무위험 수익률.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    reward: float
    discount: float
    days: tuple[date, ...]
    rewards: tuple[float, ...]
    stock_shares: tuple[float, ...]
    market_returns: tuple[float, ...]
    risk_free: tuple[float, ...]
    cash: float


def run_allocation(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    rule: AllocationRule,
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
    market_index: str | None = DEFAULT_MARKET_INDEX,
    fill: FillModel = OPEN_FILL,
    clock: DecisionClock | None = None,
    watch: str | None = None,
) -> AllocationResult:
    """포트폴리오들을 한 계좌에서 함께 굴린다. 결정 시점마다 rule이 맡길 비중과 하이퍼파라미터를 낸다.

    데이터는 열린 구간까지만 보이는 PastMarketData여야 한다(홀드아웃의 줄을 만들지 않는다).

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    engine = _make_engine(
        data=data,
        portfolios=portfolios,
        rule=rule,
        start=start,
        end=end,
        initial_cash=initial_cash,
        cost_model=cost_model,
        costs=costs,
        skip_threshold=skip_threshold,
        annualization=annualization,
        rebalance_days=rebalance_days,
        settings_days=settings_days,
        risk_aversion=risk_aversion,
        benchmark=benchmark,
        keep_snapshots=keep_snapshots,
        market_index=market_index,
        fill=fill,
        clock=clock,
        watch=watch,
    )
    lines = engine.run_days(0, len(engine.days) - 1)
    return engine.result(lines, keep_history=keep_history)


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationDay:
    """결정하는 날 장 마감의 상태에서 낸 다음 거래일의 계좌 목표와, 그것을 낸 비중과 결정.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    day: date
    target: TargetWeights
    portfolio_targets: Mapping[str, TargetWeights]
    tranches: Mapping[str, tuple[tuple[TargetWeights, bool], ...]]
    weights: Mapping[str, Decimal]
    cash_weight: Decimal
    decided: bool
    last_decision: DecisionRecord
    first_decision_day: date
    settings: Mapping[str, Mapping[str, str | float]]
    trades: bool
    lines: tuple[AccountLine, ...]
    decisions: tuple[DecisionRecord, ...]


def decide_allocation_day(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    rule: AllocationRule,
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
    market_index: str | None = DEFAULT_MARKET_INDEX,
    fill: FillModel = OPEN_FILL,
    clock: DecisionClock | None = None,
    watch: str | None = None,
) -> AllocationDay:
    """run_allocation과 같이 end까지 굴리고, end 장 마감에 정해 다음 거래일의 계좌 목표를 낸다.

    end 뒤의 시세는 읽지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    engine = _make_engine(
        data=PastMarketData(data, end),
        portfolios=portfolios,
        rule=rule,
        start=start,
        end=end,
        initial_cash=initial_cash,
        cost_model=cost_model,
        costs=costs,
        skip_threshold=skip_threshold,
        annualization=annualization,
        rebalance_days=rebalance_days,
        settings_days=settings_days,
        risk_aversion=risk_aversion,
        benchmark=benchmark,
        keep_snapshots=False,
        market_index=market_index,
        fill=fill,
        clock=clock,
        watch=watch,
    )
    if engine.days[-1] != end:
        raise ValueError(f"{end} is not a trading day of the market data")
    position = len(engine.days) - 1
    lines = engine.run_days(0, position)
    past = PastMarketData(engine.data, end)
    decided = position % engine.rebalance_days == 0
    if decided:
        inputs = engine._inputs(position, past)
        decision = engine.rule.decide(inputs)
        engine.decisions.append(DecisionRecord(day=end, inputs=inputs, decision=decision))
        engine._apply(decision, position)
    targets: dict[str, _Target] = {}
    portfolio_targets: dict[str, TargetWeights] = {}
    tranches: dict[str, tuple[tuple[TargetWeights, bool], ...]] = {}
    for name, runs in engine.runs.items():
        # 다음 거래일에 run_allocation이 할 결정과 같다. 굴리기는 여기서 끝나므로 전략의 상태가 바뀌어도 된다.
        decisions = [run.decide(past) for run in runs]
        weights, kept, trades = _portfolio_target(runs, decisions)
        targets[name] = _Target(weights=weights, kept=kept, trades=trades, cost=Decimal(0), equity=_equity(runs))
        portfolio_targets[name] = _combine({name: targets[name]}, {name: Decimal(1)}, past.as_of).target
        tranches[name] = tuple(
            (
                _held(run, past) if decision is None else decision.target,
                decision is not None,
            )
            for run, decision in zip(runs, decisions, strict=True)
        )
    return AllocationDay(
        day=end,
        target=_combine(targets, engine.weights, past.as_of).target,
        portfolio_targets=MappingProxyType(portfolio_targets),
        tranches=MappingProxyType(tranches),
        weights=MappingProxyType(dict(engine.weights)),
        cash_weight=1 - sum(engine.weights.values(), Decimal(0)),
        decided=decided,
        last_decision=engine.decisions[-1],
        first_decision_day=engine.days[0],
        settings=MappingProxyType({name: dict(values) for name, values in engine.settings.items()}),
        trades=decided or any(item.trades for item in targets.values()),
        lines=tuple(lines),
        decisions=tuple(engine.decisions),
    )


def _held(run: _Run, past: PastMarketData) -> TargetWeights:
    """오늘 고르지 않는 몫의 지금 보유 비중."""
    weights = {
        item: weight.quantize(_WEIGHT_UNIT, rounding=ROUND_FLOOR)
        for item, weight in run._portfolio.weights().items()
    }
    weights = {item: weight for item, weight in weights.items() if weight > 0}
    return TargetWeights(
        as_of=past.as_of, weights=weights, cash={Currency.KRW: 1 - sum(weights.values(), Decimal(0))}
    )


def _make_engine(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    rule: AllocationRule,
    start: date,
    end: date,
    initial_cash: Decimal,
    cost_model: CostModel,
    costs: TradeCosts | None,
    skip_threshold: Decimal,
    annualization: int,
    rebalance_days: int,
    settings_days: int,
    risk_aversion: float,
    benchmark: Mapping[date, float] | None,
    keep_snapshots: bool,
    market_index: str | None,
    fill: FillModel = OPEN_FILL,
    clock: DecisionClock | None = None,
    watch: str | None = None,
) -> "_Engine":
    """인자를 검사하고 함께 굴릴 계좌를 만든다. run_allocation과 학습 고리가 함께 쓴다."""
    if not isinstance(data, PastMarketData):
        raise TypeError("data must be PastMarketData that ends before the holdout")
    if not isinstance(rule, AllocationRule):
        raise TypeError(f"rule must be AllocationRule, got {type(rule).__name__}")
    if not portfolios:
        raise ValueError("portfolios must not be empty")
    names = [spec.name for spec in portfolios]
    if len(set(names)) != len(names):
        raise ValueError(f"portfolio names must not repeat, got {names}")
    if watch is not None and watch not in names:
        raise ValueError(f"watch must be one of the portfolios {sorted(names)}, got {watch!r}")
    require_run_settings(initial_cash, cost_model, skip_threshold, annualization)
    if not isinstance(fill, FillModel):
        raise TypeError(f"fill must be FillModel, got {type(fill).__name__}")
    for value, name in ((rebalance_days, "rebalance_days"), (settings_days, "settings_days")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer, got {value!r}")
    return _Engine(
        data=data,
        specs=portfolios,
        rule=rule,
        days=list(_days_with_previous(data.trading_days(), start, end)),
        initial_cash=initial_cash,
        cost_model=cost_model,
        costs=_trade_costs(cost_model) if costs is None else costs,
        skip_threshold=skip_threshold,
        annualization=annualization,
        rebalance_days=rebalance_days,
        settings_days=settings_days,
        risk_aversion=risk_aversion,
        benchmark=benchmark or {},
        keep_snapshots=keep_snapshots,
        market_index=market_index,
        fill=fill,
        clock=clock,
        watch=watch,
    )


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
    running = RunningReport(benchmark=benchmark, annualization=annualization, **report)
    history = []
    for line in lines:
        if _unlearned(line, positions, answer_days):
            running.add(line)
            history.append(running.make())
    return tuple(history)


def _unlearned(line: Mapping[str, Any], positions: Mapping[date, int], answer_days: int) -> bool:
    end = line.get("training_end")
    if end is None:
        return True
    day = date.fromisoformat(str(line["day"]))
    trained = positions.get(date.fromisoformat(str(end)))
    return trained is not None and trained + answer_days <= positions[day]


class _Trail:
    """포트폴리오 하나의 지난 날들: 줄, 배우지 않은 날의 줄, 그 줄로 이어 셈하는 명세.

    지난 날의 줄은 바뀌지 않으므로 결정할 때마다 새로 생긴 날만 더한다.
    """

    def __init__(self, spec: PortfolioSpec, runs: Sequence[_Run], engine: "_Engine") -> None:
        self.lines: list[dict[str, Any]] = []
        self.usable: list[dict[str, Any]] = []
        self.options = _report_options(spec)
        self.report = RunningReport(
            benchmark=engine.benchmark, annualization=engine.annualization, **self.options
        )
        self._spec = spec
        self._engine = engine
        with localcontext() as context:
            context.prec = _PRECISION
            self._equity = sum((run._initial_equity for run in runs), Decimal(0))

    def follow(self, runs: Sequence[_Run]) -> None:
        """몫들의 기록에서 아직 줄로 만들지 않은 날을 더한다."""
        engine, spec = self._engine, self._spec
        settings = engine.settings_by_day[spec.name]
        for same_day in zip(*(run._records[len(self.lines) :] for run in runs), strict=True):
            day = same_day[0].day
            if len(runs) == 1:
                record, cost = same_day[0], runs[0]._costs.get(day, Decimal(0))
            else:
                with localcontext() as context:
                    context.prec = _PRECISION
                    record = _merge_records(same_day)
                    cost = sum((run._costs.get(day, Decimal(0)) for run in runs), Decimal(0)) or Decimal(0)
            position = engine.positions[day]
            trained = None
            if spec.model_days is not None and position:
                trained = spec.model_days.get(engine.data.trading_days()[position - 1])
            line = make_line(
                record,
                previous_equity=self._equity,
                cost=cost,
                rate=engine.data.risk_free_rate(day),
                moving=[run._moving_by_day.get(day, {}) for run in runs],
                settings=settings.get(day, {}),
                training_end=trained,
            )
            self._equity = record.equity
            self.lines.append(line)
            if _unlearned(line, engine.positions, spec.answer_days):
                self.usable.append(line)
                self.report.add(line)


class _Engine:
    """함께 굴리는 일의 상태와 하루씩 앞으로 보내는 일."""

    def __init__(self, **values: Any) -> None:
        self.data: PastMarketData = values["data"]
        self.specs: Sequence[PortfolioSpec] = values["specs"]
        self.rule: AllocationRule = values["rule"]
        self.days: list[date] = values["days"]
        self.cost_model: CostModel = values["cost_model"]
        self.costs: TradeCosts = values["costs"]
        if not isinstance(self.costs, TradeCosts):
            raise TypeError(f"costs must be TradeCosts, got {type(self.costs).__name__}")
        self.market_index: str | None = values["market_index"]
        self.skip_threshold: Decimal = values["skip_threshold"]
        self.annualization: int = values["annualization"]
        self.rebalance_days: int = values["rebalance_days"]
        self.settings_days: int = values["settings_days"]
        self.risk_aversion: float = values["risk_aversion"]
        self.benchmark: Mapping[date, float] = values["benchmark"]
        self.keep_snapshots: bool = values["keep_snapshots"]
        self.initial_cash: Decimal = values["initial_cash"]
        self.fill: FillModel = values.get("fill", OPEN_FILL)
        # 상태 판 2의 정책이면 계좌 금액, 실제 현금 비중, 못 산 비중을 입력에 채운다(6.15.3). 판 1이면 비운다.
        self.account_state: bool = _wants_account_state(self.rule)
        self.account_target = Decimal(0)
        self.clock: DecisionClock | None = values.get("clock")
        self.watch: str | None = values.get("watch")
        self.markets: dict[date, _OpenMarket] = {}
        # 상장폐지된 보유를 가리는 시세 전체(받은 시세의 마지막 날까지). 다시 돌리는 일과 함께 쓴다.
        self.listings = _Listings(self.data)
        self.indexes: dict[date, Decimal] = {}
        self.settings = {spec.name: dict(spec.settings) for spec in self.specs}
        self.changed_on: dict[str, int] = {}
        self.runs: dict[str, list[_Run]] = {}
        self.hyperparameters: dict[str, tuple[Hyperparameter, ...]] = {}
        for spec in self.specs:
            strategies = list(spec.make(spec.settings))
            self.hyperparameters[spec.name] = _declared(spec, strategies)
            self.settings[spec.name] = _checked(
                spec.settings, self.hyperparameters[spec.name], spec.name
            )
            self.runs[spec.name] = [
                _Run(strategy, _Portfolio(cash, self.cost_model, self.skip_threshold, self.fill), None)
                for strategy, cash in zip(
                    strategies, _split_cash(self.initial_cash, len(strategies)), strict=True
                )
            ]
        self.account = _Run(
            _NoStrategy(), _Portfolio(self.initial_cash, self.cost_model, self.skip_threshold, self.fill), None
        )
        # 처음에는 모두 현금이다. 첫 결정이 비중을 정한다.
        self.weights: dict[str, Decimal] = {spec.name: Decimal(0) for spec in self.specs}
        self.snapshots: list[Snapshot] = []
        self.decisions: list[DecisionRecord] = []
        self.settings_by_day: dict[str, dict[date, dict]] = {spec.name: {} for spec in self.specs}
        self.positions = {day: number for number, day in enumerate(self.data.trading_days())}
        self.trails: dict[str, _Trail] = {}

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
        clone.decisions = []
        clone.settings_by_day = {name: {} for name in self.settings_by_day}
        # 다시 돌리는 계좌의 기록은 마지막 하루부터라 줄도 거기서 새로 시작한다.
        clone.trails = {}
        return clone

    def run_days(
        self,
        first: int,
        stop: int,
        *,
        first_decision: AllocationDecision | None = None,
        follow: AllocationRule | None = None,
        shares: list[float] | None = None,
    ) -> list[AccountLine]:
        """번호 first의 날 장 마감에 결정해 stop의 날까지 굴린다.

        다시 돌릴 때(first_decision)는 처음 날에 그 결정으로 정하고, 그 뒤 결정 시점에는 follow가 정한다(없으면
        정하지 않음). shares를 주면 날마다 시가의 매매 뒤 계좌의 종목 비중 합을 더한다.
        """
        lines = []
        for position in range(first, stop):
            previous, day = self.days[position], self.days[position + 1]
            past = PastMarketData(self.data, previous)
            decided = False
            if first_decision is not None:
                # 다시 돌릴 때는 처음 날에 받은 결정으로 정하고, 그 뒤로는 follow가 있을 때만 정한다.
                if position == first:
                    self._apply(first_decision, position)
                    decided = True
                elif follow is not None and position % self.rebalance_days == 0:
                    self._apply(follow.decide(self._inputs(position, past)), position)
                    decided = True
            elif position == 0 or position % self.rebalance_days == 0:
                inputs = self._inputs(position, past)
                if self.keep_snapshots:
                    self.snapshots.append(Snapshot(self, position, inputs))
                decision = self.rule.decide(inputs)
                self.decisions.append(DecisionRecord(day=self.days[position], inputs=inputs, decision=decision))
                self._apply(decision, position)
                decided = True
            lines.append(self._step(past, previous, day, decided))
            if shares is not None:
                shares.append(self._open_share(day))
        return lines

    def _open_share(self, day: date) -> float:
        """그날 시가의 매매 뒤 계좌의 종목 비중(그날의 수익률이 들지 않은 값). 시가가 없는 종목은 앞의 값으로 잰다."""
        portfolio = self.account._portfolio
        opens = self.markets[day].opens
        held = sum(
            (quantity * opens.get(instrument, portfolio.mark_of(instrument))
             for instrument, quantity in portfolio.holdings.items()),
            Decimal(0),
        )  # fmt: skip
        total = held + portfolio.cash
        return float(held / total) if total > 0 else 0.0

    def _inputs(self, position: int, past: PastMarketData) -> AllocationInputs:
        """그날 장 마감까지의 값으로 운용 규칙의 입력을 만든다."""
        day = self.days[position]
        if self.clock is not None:
            self.clock.day = day
        portfolios = {}
        for spec in self.specs:
            report = surprise = None
            if any(run._records for run in self.runs[spec.name]):
                trail = self._trail(spec)
                if trail.usable:
                    premium = None
                    if spec.predictions is not None:
                        rows = spec.predictions.get(day) or {}
                        premium = {instrument_key(item): value for item, value in rows.items()}
                    report = trail.report.make(premium)
                    surprise = measure_surprise(
                        trail.usable,
                        spec.predictions,
                        horizon_days=int(trail.options["recipe"]["horizon_days"]),
                    )
            locked = 0
            if spec.name in self.changed_on:
                locked = max(0, self.settings_days - (position - self.changed_on[spec.name]))
            portfolios[spec.name] = PortfolioInput(
                report=report,
                weight=self.weights[spec.name],
                settings=self.settings[spec.name],
                hyperparameters=self.hyperparameters[spec.name],
                settings_locked_days=locked,
                surprise=surprise,
            )
        account: dict[str, Decimal] = {}
        if self.account_state:
            account = _account_state(self.account._portfolio, self.account_target)
        return AllocationInputs(
            portfolios=portfolios,
            cash=1 - sum(self.weights.values(), Decimal(0)),
            market=measure_market_state(past, index=self.market_index),
            risk_free=daily_risk_free(past.risk_free_rate(day)),
            costs=self.costs,
            **account,
        )

    def _apply(self, decision: AllocationDecision, position: int) -> None:
        if not isinstance(decision, AllocationDecision):
            raise TypeError(f"decision must be AllocationDecision, got {type(decision).__name__}")
        if set(decision.weights) != set(self.weights):
            raise ValueError(
                f"the decision must give a weight to exactly the portfolios {sorted(self.weights)}, "
                f"got {sorted(decision.weights)}"
            )
        self.weights = {name: decision.weights[name] for name in self.weights}
        for name, values in decision.settings.items():
            if name not in self.settings:
                raise ValueError(f"unknown portfolio {name!r}")
            new = {**self.settings[name], **_checked(values, self.hyperparameters[name], name)}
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
                self.listings,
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
        if decided is not None:
            self.account_target = sum(decided.target.weights.values(), Decimal(0))
        self.account.trade(day, decided, market, index_value)
        cost = self.account._portfolio.total_cost - paid
        watched = None
        if self.watch is not None and decided is not None:
            watched = self._watched(targets[self.watch], decided, account_before, market)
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
            watched=watched,
        )

    def _watched(
        self, target: "_Target", decided: _Decided, equity: Decimal, market: _OpenMarket
    ) -> tuple[Decimal, Decimal]:
        """고른 포트폴리오가 바란 금액과, 배분 직후 모자란 금액 가운데 그 포트폴리오의 몫(Portfolio.md 12.1).

        금액은 배분하기 앞(전날 장 마감)의 계좌 금액으로 잰다. 함께 고른 종목의 모자람은 목표에 든 몫대로 나눈다.
        """
        portfolio = self.account._portfolio
        wanted = missing = Decimal(0)
        with localcontext() as context:
            context.prec = _PRECISION
            # 더하는 차례가 바뀌면 끝자리가 달라지므로 종목의 차례를 정해 둔다.
            ordered = sorted(
                target.weights.items(),
                key=lambda pair: (pair[0].market.value, pair[0].asset_class.value, pair[0].symbol),
            )
            for item, weight in ordered:
                own = self.weights[self.watch] * weight * equity  # type: ignore[index]
                goal = decided.target.weights.get(item, Decimal(0)) * equity
                if own <= 0 or goal <= 0:
                    continue
                quantity = portfolio.holdings.get(item, 0)
                held = quantity * market.opens.get(item, portfolio.mark_of(item)) if quantity else Decimal(0)
                wanted += own
                missing += max(Decimal(0), goal - held) * min(own / goal, Decimal(1))
        return wanted, missing

    def _trail(self, spec: PortfolioSpec) -> _Trail:
        """지금까지의 기록을 모두 더한 줄과 명세."""
        runs = self.runs[spec.name]
        if spec.name not in self.trails:
            self.trails[spec.name] = _Trail(spec, runs, self)
        trail = self.trails[spec.name]
        trail.follow(runs)
        return trail

    def _portfolio_result(self, name: str) -> BacktestResult:
        runs = self.runs[name]
        initial_index = self.data.index_close(self.days[0])
        results = [run.finish(initial_index, self.annualization) for run in runs]
        return results[0] if len(results) == 1 else _merge(results, self.annualization)

    def result(self, lines: Sequence[AccountLine], *, keep_history: bool) -> AllocationResult:
        last = PastMarketData(self.data, self.days[-1])
        portfolios = {spec.name: self._portfolio_result(spec.name) for spec in self.specs}
        portfolio_lines = {spec.name: tuple(self._trail(spec).lines) for spec in self.specs}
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
            decisions=tuple(self.decisions),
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


def _wants_account_state(rule: AllocationRule) -> bool:
    """규칙이 상태 판 2의 정책을 쓰는지(정책을 가진 규칙의 settings.state_version이 2)."""
    settings = getattr(getattr(rule, "policy", None), "settings", None)
    return getattr(settings, "state_version", 1) == 2


def _account_state(portfolio: Any, target: Decimal) -> dict[str, Decimal]:
    """장 마감 계좌의 금액, 실제 현금 비중, 못 산 비중(계좌의 마지막 목표의 종목 비중 합 − 실제 종목 비중, 0 이상)."""
    equity = portfolio.equity()
    if equity <= 0:
        return {}
    stocks = sum(portfolio.weights().values(), Decimal(0))
    held = min(max(portfolio.cash / equity, Decimal(0)), Decimal(1))
    unbought = min(max(target - stocks, Decimal(0)), Decimal(1))
    return {"equity": equity, "held_cash": held, "unbought": unbought}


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
    copied = _Portfolio(portfolio.cash, portfolio._cost_model, portfolio._skip_threshold, portfolio._fill)
    copied.holdings = dict(portfolio.holdings)
    copied.total_cost = portfolio.total_cost
    copied._marks = dict(portfolio._marks)
    copied._unsold = dict(portfolio._unsold)
    copied._caps = dict(portfolio._caps)
    clone = _Run(run._strategy, copied, run._allowed)
    clone._moving = run._moving
    clone._unpriced = run._unpriced
    clone._initial_equity = run._initial_equity
    clone._records = list(run._records[-1:])
    return clone


def estimate_rewards(lines: Sequence[AccountLine], *, block_days: int = DEFAULT_REBALANCE_DAYS) -> dict[str, Any]:
    """계좌의 날마다의 보상과 무위험을 넘는 수익률의 평균과 묶음 오차.

    오차는 명세의 net_return과 같이 block_days일 묶음으로 잰다. 하루뿐이면 오차는 None이다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    found: dict[str, Any] = {"day_count": len(lines)}
    for name, values in (
        ("reward", [line.reward for line in lines]),
        ("net_return", [line.daily_return - line.risk_free for line in lines]),
    ):
        found[name] = {
            "mean": math.fsum(values) / len(values) if values else None,
            "error": _block_error(values, block_days) if values else None,
        }
    return found


def _trade_costs(model: CostModel) -> TradeCosts:
    """비용 모델에서 운용 규칙에 줄 비용의 비율."""
    if isinstance(model, RateCostModel):
        return TradeCosts(
            buy=float(model.buy_fee_rate), sell=float(model.sell_fee_rate + model.sell_tax_rate)
        )
    if isinstance(model, ZeroCostModel):
        return TradeCosts(buy=0.0, sell=0.0)
    if isinstance(model, KisCostModel):
        buy, sell = model.trade_rates()
        return TradeCosts(buy=float(buy), sell=float(sell))
    raise ValueError(f"give costs for the cost model {type(model).__name__}")


def _declared(spec: PortfolioSpec, strategies: Sequence[AnyStrategy]) -> tuple[Hyperparameter, ...]:
    """밝힌 하이퍼파라미터. 주지 않았으면 처음 만든 포트폴리오 전략의 것이다."""
    if spec.hyperparameters is not None:
        return tuple(spec.hyperparameters)
    first = strategies[0] if strategies else None
    if isinstance(first, PortfolioModelStrategy):
        return tuple(first.strategy.hyperparameters)
    return ()


def _checked(values: Settings, declared: Sequence[Hyperparameter], name: str) -> dict[str, str | float]:
    """밝힌 이름만, 그 하이퍼파라미터의 check를 통과한 값만 받는다. 아니면 ValueError."""
    known = {item.name: item for item in declared}
    checked: dict[str, str | float] = {}
    for key, value in dict(values).items():
        if key not in known:
            raise ValueError(f"{name} has the undeclared hyperparameter {key!r}")
        try:
            checked[key] = known[key].check(value)
        except TypeError as error:
            raise ValueError(str(error)) from error
    return checked
