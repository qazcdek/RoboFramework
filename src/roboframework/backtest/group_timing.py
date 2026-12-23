"""GRPO 그룹 하나(포트폴리오 셋, G=18)를 결정 시점에서 다음 결정까지 다시 돌리는 시간을 잰다.

`python -m roboframework.backtest.group_timing <시세 폴더>`로 실제 시세에서 잰다. 예측은 무작위로
만들어 넣는다(시간만 재므로 값은 뜻이 없다).

@doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
"""

import random
import sys
import time
from collections.abc import Sequence
from datetime import date
from decimal import Decimal

from roboframework.allocation import RateCostModel
from roboframework.features import risk_premium_name
from roboframework.models import (
    AllocationDecision,
    CostAwareTopEqualStrategy,
    EqualWeightRule,
    LowVolatilityStrategy,
    MarketWideStrategy,
)

from .allocation_run import PortfolioSpec, run_allocation
from .market_data import DailyMarketData, PastMarketData
from .predictions import PredictionTable
from .research import ResearchSettings
from .strategy_comparison import make_portfolio_strategies

_HORIZON = 5


def time_group(
    source: DailyMarketData, *, days: int = 60, group: int = 18, universe: int = 200, seed: int = 0
) -> dict[str, float]:
    """마지막 days거래일을 세 포트폴리오로 함께 굴리고, 가운데 결정 시점에서 group개의 결정을 다시 돌린다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    trading_days = list(source.trading_days())
    data = PastMarketData(source, trading_days[-1])
    generator = random.Random(seed)
    first = data.quotes(trading_days[-days - 1])
    chosen = sorted(
        (item for item, quote in first.items() if quote.bar is not None), key=lambda item: item.symbol
    )[:universe]
    table = PredictionTable(
        prediction_name=risk_premium_name(_HORIZON),
        days={day: {item: generator.gauss(0.002, 0.01) for item in chosen} for day in trading_days},
    )
    cost = RateCostModel(
        buy_fee_rate=Decimal("0.00015"), sell_fee_rate=Decimal("0.00015"), sell_tax_rate=Decimal("0.002")
    )
    settings = ResearchSettings(
        cost_model=cost,
        initial_cash=Decimal(10**10),
        gap_days=35,
        comparison_days=40,
        holding_count=20,
        tranche_count=4,
        calibrated_architectures=(),
    )
    specs = [
        _spec(name, strategy, table, settings)
        for name, strategy in (
            ("top", CostAwareTopEqualStrategy(slots=20, horizon_days=_HORIZON)),
            ("low_volatility", LowVolatilityStrategy(slots=20, horizon_days=_HORIZON)),
            ("market_wide", MarketWideStrategy(horizon_days=_HORIZON)),
        )
    ]
    began = time.perf_counter()
    result = run_allocation(
        data=data,
        portfolios=specs,
        rule=EqualWeightRule(),
        start=trading_days[-days],
        end=trading_days[-1],
        initial_cash=settings.initial_cash,
        cost_model=cost,
        skip_threshold=Decimal("0.001"),
        keep_snapshots=True,
        keep_history=False,
    )
    whole = time.perf_counter() - began
    snapshot = result.snapshots[len(result.snapshots) // 2]
    choices = []
    for _ in range(group):
        raw = [generator.random() for _ in range(len(specs) + 1)]
        total = sum(raw)
        choices.append(
            AllocationDecision.from_shares({spec.name: raw[k] / total for k, spec in enumerate(specs)})
        )
    began = time.perf_counter()
    for choice in choices:
        snapshot.replay(choice)
    seconds = time.perf_counter() - began
    portfolio_days = group * len(specs) * 5
    return {
        "run_seconds": whole,
        "group_seconds": seconds,
        "milliseconds_per_portfolio_day": seconds / portfolio_days * 1000,
    }


def _spec(name: str, strategy: object, table: PredictionTable, settings: ResearchSettings) -> PortfolioSpec:
    return PortfolioSpec(
        name=name,
        make=lambda chosen: make_portfolio_strategies(
            table, _HORIZON, settings, strategy.with_settings(chosen), is_calibrated=True
        ),
    )


def main(arguments: Sequence[str] | None = None) -> int:
    """시세 폴더를 열어 잰 값을 출력한다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """
    from .stored_data import StoredDailyMarketData

    values = list(sys.argv[1:] if arguments is None else arguments)
    if len(values) != 1:
        print("usage: python -m roboframework.backtest.group_timing <data dir>", file=sys.stderr)
        return 2
    began = time.perf_counter()
    source = StoredDailyMarketData(values[0], end=date.today())
    loaded = time.perf_counter() - began
    found = time_group(source)
    print({"load_seconds": loaded, **found})
    return 0


if __name__ == "__main__":
    sys.exit(main())
