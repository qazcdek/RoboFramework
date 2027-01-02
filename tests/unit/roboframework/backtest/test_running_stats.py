"""이어 셈하는 평균·표준편차·묶음 오차와 명세가, 모든 날을 다시 셈한 것과 바이트까지 같은지.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
import random
import statistics
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import pytest

from roboframework.allocation import RateCostModel
from roboframework.backtest import (
    PastMarketData,
    PortfolioSpec,
    PredictionTable,
    allocation_run,
    make_daily_lines,
    make_portfolio_strategies,
    make_report,
    run_allocation,
)
from roboframework.backtest.portfolio_report import RunningReport, _block_error
from roboframework.backtest.running_stats import RunningBlocks, RunningSpread
from roboframework.features import risk_premium_name
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationRule,
    CostAwareTopEqualStrategy,
    EqualWeightRule,
    InverseVolatilityRule,
    MarketWideStrategy,
)

H = 5
COSTS = RateCostModel(
    buy_fee_rate=Decimal("0.00015"), sell_fee_rate=Decimal("0.00015"), sell_tax_rate=Decimal("0.002")
)


def _series(seed: int) -> list[float]:
    generator = random.Random(seed)
    scale = [1.0, 0.01, 1e-9, 1e-300, 1e12][seed % 5]
    values = [generator.gauss(0, 1) * scale for _ in range(70)]
    # 0, 음의 0, 상쇄되는 값, 가장 작은 수.
    return [0.0, -0.0, 0.1, -0.1, 5e-324, *values, values[0], -values[0]]


class TestRunningStats:
    """날마다 더한 값이 statistics의 값과 같다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """

    @pytest.mark.parametrize("seed", range(10))
    def test_every_prefix_is_the_same(self, seed: int) -> None:
        spread, blocks, values = RunningSpread(), {size: RunningBlocks(size) for size in (5, 7, 20)}, []
        for value in _series(seed):
            values.append(value)
            spread.add(value)
            assert spread.mean().hex() == statistics.fmean(values).hex()
            if len(values) > 1:
                assert spread.stdev().hex() == statistics.stdev(values).hex()
            for size, running in blocks.items():
                running.add(value)
                assert running.error() == _block_error(values, size)
                assert running.mean() == math.fsum(values) / len(values)

    def test_the_same_value_has_no_spread(self) -> None:
        spread = RunningSpread()
        for _ in range(3):
            spread.add(0.1)
        assert spread.stdev() == 0.0 and spread.mean() == statistics.fmean([0.1] * 3)

    @pytest.mark.parametrize("chosen", [None, -1, 40, 1000])
    @pytest.mark.parametrize("horizon", [1, 20])
    def test_the_report_of_every_prefix_is_the_same(self, chosen: int | None, horizon: int) -> None:
        generator, first = random.Random(horizon), date(2024, 1, 1)
        days = [first + timedelta(days=number) for number in range(320)]
        equity, lines = 1e8, []
        for day in days:
            change = generator.gauss(0, 0.01)
            equity *= 1 + change
            lines.append(
                {
                    "day": day.isoformat(), "equity": f"{Decimal(equity):f}", "cash_share": 0.1, "return": change,
                    "net_return": change - 1e-4, "cost_share": generator.random() * 1e-3,
                    "turnover": generator.random(), "holdings": {"000001": 0.9}, "settings": {"a": 1.0},
                }
            )  # fmt: skip
        options = {
            "recipe": {"strategy": "x", "horizon_days": horizon}, "trial_count": 3, "annualization": 252,
            "chosen_on": None if chosen is None else first + timedelta(days=chosen),
            "benchmark": {day: generator.gauss(0, 0.01) for day in days[2:] if day.day % 9},
            "rank_correlations": {day: generator.gauss(0.02, 0.1) for day in days if day.day % 4},
            "error_per_day": 0.1, "kept_periods": 1.5, "correlations": [{"with": "y"}],
        }  # fmt: skip
        running = RunningReport(**options)
        with pytest.raises(ValueError, match="must not be empty"):
            running.make()
        for count, line in enumerate(lines, start=1):
            running.add(line)
            if count < 30 or count % 17 == 0 or count > 315:
                premium = {"000001": 0.01 * count}
                assert repr(running.make(premium)) == repr(make_report(lines[:count], premium=premium, **options))


def _specs(source: object, tranches: int, trained: Callable[[int], int]) -> list[PortfolioSpec]:
    from roboframework.backtest import ResearchSettings

    generator = random.Random(3)
    table = PredictionTable(
        prediction_name=risk_premium_name(H),
        days={day: {item: generator.gauss(0.002, 0.01) for item in source.prices} for day in source.days},
    )
    research = ResearchSettings(
        cost_model=COSTS, initial_cash=Decimal(10**8), gap_days=35, comparison_days=40, holding_count=3,
        tranche_count=tranches, calibrated_architectures=(),
    )  # fmt: skip

    def make(strategy: object) -> Callable:
        return lambda chosen: make_portfolio_strategies(
            table, H, research, strategy.with_settings(chosen), is_calibrated=True
        )

    report = {"recipe": {"horizon_days": H}, "trial_count": 2}
    return [
        PortfolioSpec(
            name="top", make=make(CostAwareTopEqualStrategy(slots=3, horizon_days=H)), answer_days=H,
            model_days={day: source.days[trained(number)] for number, day in enumerate(source.days)},
            predictions=table.days, report=report | {"chosen_on": source.days[80]},
        ),
        PortfolioSpec(name="wide", make=make(MarketWideStrategy()), report=report),
    ]  # fmt: skip


def _run(source: object, specs: list[PortfolioSpec], rule: AllocationRule, every: int, **options: object) -> object:
    return run_allocation(
        data=PastMarketData(source, source.days[-1]), portfolios=specs, rule=rule, start=source.days[40],
        end=source.days[-1], initial_cash=Decimal(10**8), cost_model=COSTS, rebalance_days=every,
        benchmark={day: 0.001 * (number % 5) for number, day in enumerate(source.days)}, **options,
    )  # fmt: skip


class _LooksAhead(AllocationRule):
    """결정할 때마다 저장한 상태에서 이어 굴려 보고 안쪽 규칙을 따른다."""

    def __init__(self) -> None:
        self.engine: object = None
        self.seen: list[AllocationInputs] = []

    @property
    def name(self) -> str:
        return "looks"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        snapshot = self.engine.snapshots.pop()
        for rule in (EqualWeightRule(), InverseVolatilityRule()):
            snapshot.rollout(rule.decide(inputs), days=7, follow=InverseVolatilityRule())
        return InverseVolatilityRule().decide(inputs)


class TestInputs:
    """운용 규칙의 입력은 날마다 이어 셈해도 앞과 같고, 하루의 줄은 한 번만 만든다.

    @doc: knowledge/semantic/design/Backtest.md#615-여러-포트폴리오를-함께-굴리기
    """

    @pytest.mark.parametrize(
        ("every", "tranches", "trained"), [(5, 1, 50), (1, 3, 50), (1, 2, None)], ids=["weekly", "daily", "rolling"]
    )
    def test_reports_equal_the_ones_made_from_all_lines(
        self, market_data: Callable, random_walk: Callable, every: int, tranches: int, trained: int | None
    ) -> None:
        source = market_data(random_walk(20, 120))
        specs = _specs(source, tranches, lambda number: trained or max(0, number // 15 * 15 - 2))
        result = _run(source, specs, InverseVolatilityRule(), every)
        data = PastMarketData(source, source.days[-1])
        for spec in specs:
            lines = result.portfolio_lines[spec.name]
            whole = make_daily_lines(result.portfolios[spec.name], data=data, settings={}, model_days=spec.model_days)
            assert repr([{**line, "settings": {}} for line in lines]) == repr(list(whole))
            positions = {day: number for number, day in enumerate(source.days)}
            usable = [line for line in lines if allocation_run._unlearned(line, positions, spec.answer_days)]
            assert 0 < len(usable) and (spec.name == "wide" or len(usable) < len(lines))
            for record in result.decisions:
                until = [line for line in usable if line["day"] <= record.day.isoformat()]
                options = dict(spec.report)
                if spec.predictions is not None:
                    options["premium"] = {item.symbol: value for item, value in spec.predictions[record.day].items()}
                made = record.inputs.portfolios[spec.name].report
                benchmark = {day: 0.001 * (number % 5) for number, day in enumerate(source.days)}
                expected = make_report(until, benchmark=benchmark, annualization=252, **options) if until else None
                assert repr(None if made is None else dict(made)) == repr(expected)

    def test_later_days_do_not_change_earlier_inputs(self, market_data: Callable, random_walk: Callable) -> None:
        prices = random_walk(20, 110)
        changed = {
            item: [*series[:80], *((opening * 2, close * 3) for opening, close in series[80:])]
            for item, series in prices.items()
        }
        found = []
        for source in (market_data(prices), market_data(changed)):
            # 예측과 모델의 날은 같다. 바뀐 것은 80번째 날부터의 시세뿐이다.
            result = _run(source, _specs(source, 2, lambda number: 45), InverseVolatilityRule(), 1)
            found.append([(item.day, repr(item.inputs), repr(item.decision)) for item in result.decisions])
        same = [first == second for first, second in zip(*found, strict=True)]
        # 39번째 날부터 날마다 정한다. 80번째 날의 시세가 드는 것은 그날의 결정부터다.
        assert same[:41] == [True] * 41 and not any(same[41:])

    def test_looking_ahead_in_a_copy_does_not_touch_the_account(
        self, market_data: Callable, random_walk: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        source = market_data(random_walk(20, 90))
        rule, real = _LooksAhead(), allocation_run._make_engine

        def keep(**options: object) -> object:
            rule.engine = real(**options)
            return rule.engine

        plain = _run(source, _specs(source, 2, lambda number: 45), InverseVolatilityRule(), 5)
        monkeypatch.setattr(allocation_run, "_make_engine", keep)
        looked = _run(source, _specs(source, 2, lambda number: 45), rule, 5, keep_snapshots=True)
        assert repr(looked.decisions) == repr(plain.decisions)
        assert repr(looked.portfolio_lines) == repr(plain.portfolio_lines)

    def test_every_line_is_made_once(
        self, market_data: Callable, random_walk: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        made: list[date] = []
        real = allocation_run.make_line

        def count(record: object, **values: object) -> dict:
            made.append(record.day)
            return real(record, **values)

        monkeypatch.setattr(allocation_run, "make_line", count)
        source = market_data(random_walk(20, 90))
        result = _run(source, _specs(source, 1, lambda number: 45), InverseVolatilityRule(), 1)
        assert len(made) == 2 * len(result.lines)
