"""같은 예측 표로 지금 정책과 포트폴리오 전략들을 나란히 돌려 견준다.

@doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
"""

from bisect import bisect_left
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType

from roboframework.market import Instrument
from roboframework.models import (
    PortfolioStrategy,
    SlowTradeStrategy,
    TopEqualWeightPolicy,
)

from .comparison import adjusted_sharpe, run_benchmark
from .fills import FillSpread, measure_spread
from .market_data import DailyMarketData, PastMarketData
from .metrics import CostEffect, daily_returns, measure_costs
from .model_strategy import PortfolioModelStrategy
from .portfolio_report import (
    instrument_key,
    known_rank_correlations,
    make_daily_lines,
    make_recipe,
    make_report,
    measure_kept_periods,
    measure_outlook_error,
    portfolio_id,
    recent_correlation,
)
from .predictions import PredictionTable
from .research import ResearchSettings
from .runner import AnyStrategy, BacktestResult, run_tranches
from .splits import HoldoutSplit
from .validation import make_schedule, make_strategies, open_prediction_period

POLICY = "policy"


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyRun:
    """전략 하나를 한 기간에 새 현금으로 돌린 결과.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """

    backtest: BacktestResult
    costs: CostEffect
    adjusted_sharpe: float
    fills: FillSpread | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ComparedPeriod:
    """한 기간에 지금 정책(`policy`)과 전략들을 돌린 결과. 정책이 맨 앞이다.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """

    start: date
    end: date
    runs: Mapping[str, StrategyRun]


@dataclass(frozen=True, slots=True, kw_only=True)
class StrategyComparison:
    """비교 기간과 검증 구간 전체의 결과, 검증 구간 전체의 날마다의 줄과 마지막 날의 명세.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """

    split: HoldoutSplit
    comparison: ComparedPeriod
    whole: ComparedPeriod
    lines: Mapping[str, tuple[Mapping[str, object], ...]]
    reports: Mapping[str, Mapping[str, object]]


# 몫을 나누지 않고 몫 하나로 날마다 고르는 전략(Portfolio.md 13.1의 C, 13.5).
# @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
DAILY_SINGLE_TRANCHE: tuple[type[PortfolioStrategy], ...] = (SlowTradeStrategy,)


def make_portfolio_strategies(
    predictions: PredictionTable,
    horizon_days: int,
    settings: ResearchSettings,
    strategy: PortfolioStrategy,
    *,
    is_calibrated: bool,
    expanded_day: date | None = None,
) -> list[PortfolioModelStrategy]:
    """지금 정책과 같은 몫과 고르는 날로, 포트폴리오 전략이 고르는 몫들.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """
    if isinstance(strategy, DAILY_SINGLE_TRANCHE):
        # 늦춤을 스스로 하는 전략은 몫을 나누면 늦춤이 두 번 걸린다. 몫 하나로 날마다 고른다.
        return [
            PortfolioModelStrategy(
                predictions=predictions,
                strategy=strategy,
                costs=settings.trade_costs,
                is_calibrated=is_calibrated,
                horizon_days=horizon_days,
                rebalance_days=1,
                expanded_day=expanded_day,
            )
        ]
    schedule = make_schedule(horizon_days, settings)
    return [
        PortfolioModelStrategy(
            predictions=predictions,
            strategy=strategy,
            costs=settings.trade_costs,
            is_calibrated=is_calibrated,
            horizon_days=horizon_days,
            rebalance_days=horizon_days,
            offset=offset,
            expanded_day=expanded_day,
        )
        for offset in schedule.offsets
    ]


def compare_strategies(
    *,
    data: DailyMarketData,
    as_of: date,
    predictions: PredictionTable,
    horizon_days: int,
    start: date,
    settings: ResearchSettings,
    strategies: Mapping[str, PortfolioStrategy],
    is_calibrated: bool,
    experiment: str,
    parameters: Mapping[str, Mapping[str, object]] | None = None,
    model_days: Mapping[date, date] | None = None,
    trial_count: int = 0,
    returns: Mapping[date, Mapping[Instrument, float]] | None = None,
    answer_days: int | None = None,
    chosen_on: Mapping[str, date] | None = None,
) -> StrategyComparison:
    """같은 예측으로 지금 정책과 전략들을 비교 기간과 검증 구간 전체에서 저마다 새 현금으로 돌린다.

    `experiment`는 예측을 낸 실험(이나 합친 것)의 ID이고, `parameters`는 전략마다 만들 때 정한
    값이다. 둘 다 명세의 만드는 법에 적는다.

    @doc: knowledge/semantic/design/Backtest.md#612-전략-견주기
    """
    plans = _plans(predictions, horizon_days, settings, strategies, is_calibrated)
    split, open_data = open_prediction_period(data, as_of, predictions, start, settings)
    comparison_start = open_data.trading_days()[-settings.comparison_days]
    comparison = _run_period(open_data, plans, settings, comparison_start)
    whole, benchmark = _run_period_with_benchmark(open_data, plans, settings, start)
    recipes = {
        POLICY: {
            "strategy": TopEqualWeightPolicy(
                count=settings.holding_count, horizon_days=horizon_days
            ).manifest.name,
            "experiment": experiment,
            "horizon_days": horizon_days,
            "uses_forecast": True,
            "is_calibrated": is_calibrated,
            "parameters": {"holding_count": settings.holding_count},
            "hyperparameters": [],
        }
    }
    chosen = dict(parameters or {})
    for name, strategy in strategies.items():
        recipes[name] = make_recipe(
            strategy,
            experiment=experiment,
            horizon_days=horizon_days,
            is_calibrated=is_calibrated,
            parameters=chosen.get(name, {}),
        )
    lines = {
        name: make_daily_lines(
            run.backtest,
            data=open_data,
            settings={} if name == POLICY else strategies[name].settings,
            model_days=model_days,
        )
        for name, run in whole.runs.items()
    }
    trading_days = open_data.trading_days()
    answer = horizon_days if answer_days is None else answer_days
    rows = predictions.days
    quality = None
    if returns is not None:
        quality = (
            known_rank_correlations(
                rows, returns, trading_days=trading_days, answer_days=answer, last_day=open_data.last_day
            ),
            measure_kept_periods(
                rows,
                returns,
                trading_days=trading_days,
                horizon_days=horizon_days,
                answer_days=answer,
                last_day=open_data.last_day,
            ),
        )
    rates = open_data.risk_free_rates()
    last = predictions.on(open_data.last_day)
    premium = {instrument_key(item): value for item, value in last.items()}
    reports = {}
    for name, recipe in recipes.items():
        uses_forecast = name == POLICY or strategies[name].uses_forecast
        correlations = []
        for other in recipes:
            if other == name:
                continue
            value, count = recent_correlation(lines[name], lines[other])
            correlations.append(
                {
                    "portfolio": portfolio_id(recipes[other]),
                    "value": value,
                    "day_count": count,
                    "source": "returns",
                }
            )
        reports[name] = make_report(
            lines[name],
            recipe=recipe,
            benchmark=benchmark,
            annualization=settings.annualization,
            trial_count=trial_count,
            premium=premium if uses_forecast else None,
            correlations=correlations,
            chosen_on=None if chosen_on is None else chosen_on.get(name),
            **(
                {}
                if quality is None or not uses_forecast
                else {
                    "rank_correlations": quality[0],
                    "kept_periods": quality[1],
                    "error_per_day": measure_outlook_error(
                        rows,
                        returns,
                        {record.day: record.weights for record in whole.runs[name].backtest.records},
                        rates,
                        trading_days=trading_days,
                        horizon_days=horizon_days,
                        answer_days=answer,
                        last_day=open_data.last_day,
                    ),
                }
            ),
        )
    return StrategyComparison(
        split=split,
        comparison=comparison,
        whole=whole,
        lines=MappingProxyType(lines),
        reports=MappingProxyType(reports),
    )


def _plans(
    predictions: PredictionTable,
    horizon_days: int,
    settings: ResearchSettings,
    strategies: Mapping[str, PortfolioStrategy],
    is_calibrated: bool,
) -> dict[str, list[AnyStrategy]]:
    """이름마다 몫들의 전략. 틀린 전략은 시세를 읽기 전에 알린다."""
    if not isinstance(strategies, Mapping):
        raise TypeError(f"strategies must be a mapping, got {type(strategies).__name__}")
    if not strategies:
        raise ValueError("strategies must not be empty")
    plans: dict[str, list[AnyStrategy]] = {
        POLICY: list(make_strategies(predictions, horizon_days, settings))
    }
    for name, strategy in strategies.items():
        if not isinstance(name, str):
            raise TypeError(f"strategy names must be str, got {type(name).__name__}")
        if not name.strip() or name == POLICY:
            raise ValueError(f"strategy name must not be empty or {POLICY!r}, got {name!r}")
        plans[name] = list(
            make_portfolio_strategies(
                predictions, horizon_days, settings, strategy, is_calibrated=is_calibrated
            )
        )
    return plans


def _run_period(
    data: PastMarketData,
    plans: Mapping[str, list[AnyStrategy]],
    settings: ResearchSettings,
    start: date,
) -> ComparedPeriod:
    return _run_period_with_benchmark(data, plans, settings, start)[0]


def _run_period_with_benchmark(
    data: PastMarketData,
    plans: Mapping[str, list[AnyStrategy]],
    settings: ResearchSettings,
    start: date,
) -> tuple[ComparedPeriod, Mapping[date, float]]:
    end = data.last_day
    _require_index_history(data, plans, start)
    benchmark = run_benchmark(data, start, end)
    runs = {}
    fills = settings.fills()
    for name, strategies in plans.items():
        # 체결 씨앗마다 돌린다. 첫 씨앗의 실행이 결과의 나머지 값을 낸다.
        backtests = [
            run_tranches(
                data=data,
                strategies=strategies,
                start=start,
                end=end,
                initial_cash=settings.initial_cash,
                cost_model=settings.cost_model,
                skip_threshold=settings.skip_threshold,
                annualization=settings.annualization,
                fill=fill,
            )
            for fill in fills
        ]
        costs = [
            measure_costs(
                item.records, item.costs, initial_equity=item.initial_equity, annualization=settings.annualization
            )
            for item in backtests
        ]
        sharpes = [
            adjusted_sharpe(
                daily_returns(item.records, initial_equity=item.initial_equity),
                benchmark,
                annualization=settings.annualization,
            )
            for item in backtests
        ]
        spread = measure_spread(
            fills, {"adjusted_sharpe": sharpes, "total_return": [item.total_return for item in costs]}
        )
        runs[name] = StrategyRun(
            backtest=backtests[0],
            costs=costs[0],
            adjusted_sharpe=sharpes[0] if spread is None else spread.values["adjusted_sharpe"].mean,
            fills=spread,
        )
    period = ComparedPeriod(start=start, end=end, runs=MappingProxyType(runs))
    return period, benchmark


def _require_index_history(data: PastMarketData, plans: Mapping[str, list[AnyStrategy]], start: date) -> None:
    """기본 지표 밖의 통계량(베타, 일수익률 흐름)의 창이 start 앞의 시세로 다 차는지 본다. 모자라면 ValueError.

    모자란 채 돌리면 앞쪽 날은 그 값이 없어 모두 현금이 되고 성적이 전략의 것이 아니게 된다.
    기본 지표만 쓰는 전략은 보지 않아 앞과 같다.
    """
    before = bisect_left(data.trading_days(), start)
    for name, strategies in plans.items():
        for strategy in strategies:
            if isinstance(strategy, PortfolioModelStrategy) and strategy.needs_long_history and strategy.history_days > before:
                raise ValueError(
                    f"{name} needs {strategy.history_days} trading days before {start}, the data has {before}"
                )
