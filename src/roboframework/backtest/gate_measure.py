"""1층 관문의 값을 재는 실행: 예측 표를 체결 씨앗마다 돌린 날마다의 수익, IC, 가짜 알파 배율, 폐지 검사.

@doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
"""

import math
import random
import statistics
from bisect import bisect_left, bisect_right
from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import pairwise

from roboframework.market import Instrument
from roboframework.models import (
    AllocationRule,
    Experiment,
    ExperimentModel,
    compute_experiment_future_returns,
    correlate_predictions,
    daily_mean,
)

from .allocation_run import PortfolioSpec, run_allocation
from .comparison import run_benchmark
from .fills import FillModel
from .market_data import DailyMarketData, PastMarketData, require_day
from .metrics import daily_returns, measure_costs
from .predictions import PredictionTable, predict_days, refuse_tool_columns
from .research import ResearchSettings
from .runner import DELISTED_HALT_DAYS, AnyStrategy, BacktestResult, run_tranches
from .validation import make_schedule, make_strategies

# 폐지 전 마지막 이만큼의 봉 안에 산 것을 정리매매 안의 매수로 본다(Experiments.md 9.6).
# @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
LIQUIDATION_BARS = 7
# 가짜 알파 배율을 잴 때 만드는 가짜 알파의 수.
# @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
NULL_SCALE_COUNT = 50
# 우리 계좌의 돈(Portfolio.md 12.1). 여러 포트폴리오를 합친 계좌는 이 돈으로 돌린다.
# @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
# @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
OUR_ACCOUNT_CASH = Decimal(10_000_000)
# 이보다 덜 닮게 자른다. 알파 검사와 같은 값이다.
_MAX_PERSISTENCE = 0.99


@dataclass(frozen=True, slots=True, kw_only=True)
class GateMeasure:
    """예측 표 하나를 한 구간에서 체결 씨앗마다 돌린 값. 판정은 부르는 쪽이 한다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """

    start: date
    end: date
    seed_returns: tuple[dict[date, float], ...]
    benchmark: dict[date, float]
    annual_costs: tuple[float, ...]
    daily_ic: dict[date, float] | None
    null_scale: float | None
    backtest: BacktestResult = field(repr=False)

    def returns_document(self) -> dict[str, object]:
        """날마다의 수익 파일에 적는 JSON 값. 백테스트의 자세한 값은 넣지 않는다."""
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "seed_returns": [{day.isoformat(): value for day, value in seed.items()} for seed in self.seed_returns],
            "benchmark": {day.isoformat(): value for day, value in self.benchmark.items()},
            "annual_costs": list(self.annual_costs),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class DelistingCheck:
    """9.6의 폐지 검사에 쓰는 값. 폐지 목록은 여기서만 쓰고 예측과 전략에는 보이지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """

    liquidation_buy_count: int
    liquidation_pnl: float
    gross_pnl: float
    rewritten_row_count: int
    rewritten_daily_ic: dict[date, float] | None
    missing_adjusted_share: float
    unpriced_share: float
    capped_count: int

    @property
    def liquidation_share(self) -> float:
        """정리매매 안의 매수가 낳은 손익의 절댓값 ÷ 전체 손익(비용 전)의 절댓값. 전체가 0이면 무한대."""
        if self.liquidation_pnl == 0:
            return 0.0
        return math.inf if self.gross_pnl == 0 else abs(self.liquidation_pnl) / abs(self.gross_pnl)

    def to_document(self) -> dict[str, object]:
        """장부에 적는 JSON 값(날마다의 값은 빼고 수만)."""
        return {
            "liquidation_buy_count": self.liquidation_buy_count,
            "liquidation_pnl": self.liquidation_pnl,
            "gross_pnl": self.gross_pnl,
            "liquidation_share": None if math.isinf(self.liquidation_share) else self.liquidation_share,
            "rewritten_row_count": self.rewritten_row_count,
            "missing_adjusted_share": self.missing_adjusted_share,
            "unpriced_share": self.unpriced_share,
            "capped_count": self.capped_count,
        }


def predict_table(model: ExperimentModel, data: DailyMarketData, days: Sequence[date]) -> PredictionTable:
    """저장 모델로 정한 날을 이른 날부터 예측해 표에 적는다. 마지막 날 뒤의 시세는 읽지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    refuse_tool_columns(model.experiment, "for a confirmation or the locked test")
    visible = data if isinstance(data, PastMarketData) else PastMarketData(data, days[-1])
    predicted = predict_days(model, visible, days)
    return PredictionTable(
        prediction_name=model.experiment.prediction_name,
        days={day: item.predictions for day, item in predicted.items()},
    )


def period_days(data: DailyMarketData, start: date, end: date, *, horizon_days: int, settings: ResearchSettings) -> list[date]:
    """start부터 end까지의 거래일에, 첫날에 물려받을 몫마다의 고르는 날을 앞에 더한 것. 표에 적을 날이다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    trading_days = PastMarketData(data, require_day(end, "end")).trading_days()
    first = bisect_left(trading_days, require_day(start, "start"))
    if first >= len(trading_days):
        raise ValueError(f"no trading day from {start} to {end}")
    return [
        *make_schedule(horizon_days, settings).choice_days(trading_days[:first]),
        *trading_days[first:],
    ]


def future_returns(
    data: DailyMarketData, experiment: Experiment, table: PredictionTable, *, start: date, end: date, answer_end: date
) -> dict[date, dict[Instrument, float]]:
    """표의 start~end의 날 가운데 정답이 answer_end 안에서 나오는 날의 정답. 종목은 그날 표의 종목이다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    visible = PastMarketData(data, require_day(answer_end, "answer_end"))
    days = visible.trading_days()
    last = len(days) - 1 - experiment.answer_days
    universes = {
        day: tuple(row)
        for day, row in table.days.items()
        if start <= day <= end and row and day in days and bisect_left(days, day) <= last
    }
    if not universes:
        return {}
    length = len(days) - bisect_left(days, min(universes))
    return compute_experiment_future_returns(
        experiment,
        days[-length:],
        visible.daily_series(length, full_bars=experiment.uses_full_bars),
        universes,
    )


def daily_ic(table: PredictionTable, returns: Mapping[date, Mapping[Instrument, float]]) -> dict[date, float]:
    """정답이 있는 날마다 예측과 정답의 순위 상관. 잴 수 없는 날은 뺀다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    days = [day for day in returns if returns[day]]
    found = correlate_predictions(
        {day: {item: table.days[day][item] for item in returns[day]} for day in days},
        {day: returns[day] for day in days},
    )
    return dict(found.daily)


def estimate_null_scale(
    table: PredictionTable,
    returns: Mapping[date, Mapping[Instrument, float]],
    *,
    lag: int,
    count: int = NULL_SCALE_COUNT,
    seed: int = 0,
) -> float:
    """예측이 이웃한 날에 닮은 만큼 닮고 정답과 관계없는 가짜 예측 count개의 깎은 t값이 흩어진 크기.

    알파 검사의 가짜 알파 배율(Models.md 13.2)과 같은 방법이다. 잴 날이 셋보다 적으면 1이다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    @doc: knowledge/semantic/design/Experiments.md#914-관문-1의-값을-보는-명령
    @doc: knowledge/semantic/design/Experiments.md#912-만든-바탕
    """
    days = sorted(day for day in returns if len(returns[day]) > 1)
    if len(days) < 3:
        return 1.0
    level = min(max(_persistence(table, days), 0.0), _MAX_PERSISTENCE)
    noise = math.sqrt(1 - level * level)
    rng = random.Random(f"{seed}-{level}")
    squares = []
    for _ in range(count):
        state: dict[Instrument, float] = {}
        values = []
        for day in days:
            items = list(returns[day])
            state = {
                item: level * state[item] + noise * rng.gauss(0, 1) if item in state else rng.gauss(0, 1)
                for item in items
            }
            correlation = _spearman([state[item] for item in items], [returns[day][item] for item in items])
            if correlation is not None:
                values.append(correlation)
        squares.append(daily_mean(values, lag).t ** 2)
    scale = math.sqrt(statistics.fmean(squares))
    return scale if scale > 0 else 1.0


def measure_table(
    data: DailyMarketData,
    table: PredictionTable,
    *,
    horizon_days: int,
    settings: ResearchSettings,
    start: date,
    end: date,
    returns: Mapping[date, Mapping[Instrument, float]] | None = None,
    null_scale: float | None = None,
    fills: Sequence[FillModel] | None = None,
) -> GateMeasure:
    """표를 start~end에서 연구 설정의 체결 씨앗마다 몫으로 나눠 돌린다. end 뒤의 시세는 읽지 않는다.

    fills를 주면 연구 설정의 것 대신 그 체결 모델들로 돌린다(씨앗을 늘려 다시 잴 때).

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    return measure_strategies(
        data,
        make_strategies(table, horizon_days, settings),
        settings=settings,
        start=start,
        end=end,
        fills=fills,
        daily_ic=None if returns is None else daily_ic(table, returns),
        null_scale=null_scale,
    )


def measure_strategies(
    data: DailyMarketData,
    strategies: Sequence[AnyStrategy],
    *,
    settings: ResearchSettings,
    start: date,
    end: date,
    initial_cash: Decimal | None = None,
    skip_threshold: Decimal | None = None,
    fills: Sequence[FillModel] | None = None,
    daily_ic: dict[date, float] | None = None,
    null_scale: float | None = None,
) -> GateMeasure:
    """몫마다의 전략을 start~end에서 체결 씨앗마다 돌린다. 현금과 건너뛰기를 주지 않으면 연구 설정의 것이다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    visible = PastMarketData(data, require_day(end, "end"))
    backtests = [
        run_tranches(
            data=visible,
            strategies=strategies,
            start=start,
            end=end,
            initial_cash=settings.initial_cash if initial_cash is None else initial_cash,
            cost_model=settings.cost_model,
            skip_threshold=settings.skip_threshold if skip_threshold is None else skip_threshold,
            annualization=settings.annualization,
            fill=fill,
        )
        for fill in (settings.fills() if fills is None else fills)
    ]
    return GateMeasure(
        start=start,
        end=end,
        seed_returns=tuple(
            dict(daily_returns(item.records, initial_equity=item.initial_equity)) for item in backtests
        ),
        benchmark=dict(run_benchmark(visible, start, end)),
        annual_costs=tuple(
            measure_costs(
                item.records, item.costs, initial_equity=item.initial_equity, annualization=settings.annualization
            ).annual_cost
            for item in backtests
        ),
        daily_ic=daily_ic,
        null_scale=null_scale,
        backtest=backtests[0],
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountMeasure:
    """여러 포트폴리오를 합친 계좌를 체결 씨앗마다 돌린 날마다의 수익과, 지켜본 포트폴리오가 사지 못한 몫의 평균.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """

    seed_returns: tuple[dict[date, float], ...]
    benchmark: dict[date, float]
    unbought_share: float | None


def measure_account(
    data: DailyMarketData,
    portfolios: Sequence[PortfolioSpec],
    rule: AllocationRule,
    *,
    settings: ResearchSettings,
    start: date,
    end: date,
    rebalance_days: int,
    watch: str | None = None,
    fills: Sequence[FillModel] | None = None,
) -> AccountMeasure:
    """포트폴리오들을 한 계좌(OUR_ACCOUNT_CASH)에서 rule로 나눠 start~end에서 체결 씨앗마다 돌린다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    visible = PastMarketData(data, require_day(end, "end"))
    benchmark = dict(run_benchmark(visible, start, end))
    seeds, unbought = [], []
    for fill in settings.fills() if fills is None else fills:
        found = run_allocation(
            data=visible,
            portfolios=portfolios,
            rule=rule,
            start=start,
            end=end,
            initial_cash=OUR_ACCOUNT_CASH,
            cost_model=settings.cost_model,
            costs=settings.trade_costs,
            skip_threshold=settings.skip_threshold,
            annualization=settings.annualization,
            rebalance_days=rebalance_days,
            benchmark=benchmark,
            keep_history=False,
            # 단순한 규칙은 시장 상태를 쓰지 않으므로 지수가 없는 날에도 잰다.
            market_index=None,
            fill=fill,
            watch=watch,
        )
        seeds.append({line.day: line.daily_return for line in found.lines})
        watched = [line.watched for line in found.lines if line.watched is not None]
        wanted = sum((item[0] for item in watched), Decimal(0))
        if wanted > 0:
            unbought.append(float(sum((item[1] for item in watched), Decimal(0)) / wanted))
    return AccountMeasure(
        seed_returns=tuple(seeds),
        benchmark=benchmark,
        unbought_share=statistics.fmean(unbought) if unbought else None,
    )


def index_returns(result: BacktestResult) -> dict[date, float]:
    """백테스트의 날마다 지수(배당을 뺀 코스피) 수익률. 씨앗과 관계없이 같다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    values = [result.initial_index, *(record.index_value for record in result.records)]
    return {
        record.day: float(after / before - 1) if before else 0.0
        for record, before, after in zip(result.records, values[:-1], values[1:], strict=True)
    }


def excess_mean(measure: GateMeasure) -> dict[date, float]:
    """씨앗 평균의 날마다 수익에서 지수 수익률을 뺀 초과수익(Backtest.md 3.6의 x_t).

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    index = index_returns(measure.backtest)
    return {
        day: statistics.fmean(seed[day] for seed in measure.seed_returns) - index[day] for day in measure.benchmark
    }


def market_adjusted(returns: Mapping[date, float], benchmark: Mapping[date, float]) -> dict[date, float]:
    """바구니로 회귀한 기울기만큼의 시장 몫을 뺀 날마다의 수익(절편 + 잔차).

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    if returns.keys() != benchmark.keys():
        raise ValueError("returns and benchmark must have the same days")
    days = list(returns)
    market = [benchmark[day] for day in days]
    own = [returns[day] for day in days]
    market_mean, own_mean = statistics.fmean(market), statistics.fmean(own)
    x = [value - market_mean for value in market]
    xx = math.sumprod(x, x)
    beta = math.sumprod(x, [value - own_mean for value in own]) / xx if xx > 0 else 0.0
    return {day: value - beta * benchmark[day] for day, value in zip(days, own, strict=True)}


def check_delistings(
    data: DailyMarketData,
    result: BacktestResult,
    *,
    table: PredictionTable,
    returns: Mapping[date, Mapping[Instrument, float]],
    answer_days: int,
    start: date,
    end: date,
    universe_size: int = 200,
) -> DelistingCheck:
    """정리매매 안의 매수, 다음 가격이 없는 정답, 수정주가가 없는 종목, 버린 마지막 봉, 자른 뜀을 잰다.

    폐지는 data의 마지막 날 앞에 행이 끝나고 다시 나오지 않은 것이다. data는 end 뒤의 날(정답의 날)을 볼 수 있다.

    @doc: knowledge/semantic/design/Backtest.md#617-관문의-값을-재는-실행
    """
    days = data.trading_days()
    first = bisect_left(days, start)
    last_listed: dict[Instrument, int] = {}
    last_traded: dict[Instrument, int] = {}
    last_close: dict[Instrument, Decimal] = {}
    recent_bars: dict[Instrument, deque[int]] = {}
    buy_closes: dict[tuple[date, Instrument], Decimal] = {}
    bought = {(day, item): quantity for day, orders in result.trades.items() for item, quantity in orders.items() if quantity > 0}
    for position in range(first, len(days)):
        day = days[position]
        for item, quote in data.quotes(day).items():
            last_listed[item] = position
            if quote.bar is not None:
                last_traded[item] = position
                last_close[item] = quote.bar.close
                recent_bars.setdefault(item, deque(maxlen=LIQUIDATION_BARS)).append(position)
                if (day, item) in bought:
                    buy_closes[(day, item)] = quote.bar.close
    final = len(days) - 1
    delisted = {item for item, position in last_listed.items() if position < final}
    # 마지막 거래 뒤 DELISTED_HALT_DAYS를 넘게 정지된 채 끝난 것은 R71이 0으로 센다.
    zeroed = {item for item in delisted if last_listed[item] - last_traded.get(item, -1) > DELISTED_HALT_DAYS}
    liquidation_count = 0
    liquidation_pnl = 0.0
    for (day, item), quantity in bought.items():
        if item not in delisted or item not in recent_bars or (day, item) not in buy_closes:
            continue
        if bisect_left(days, day) not in recent_bars[item]:
            continue
        liquidation_count += 1
        exit_price = 0.0 if item in zeroed else float(last_close[item])
        liquidation_pnl += quantity * (exit_price - float(buy_closes[(day, item)]))
    gross = float(result.records[-1].equity - result.initial_equity + result.total_cost) if result.records else 0.0
    rewritten: dict[date, dict[Instrument, float]] = {}
    count = 0
    for day, row in returns.items():
        position = bisect_left(days, day)
        answer = min(position + answer_days, final)
        changed = dict(row)
        for item in row:
            if item in zeroed and last_traded.get(item, -1) <= answer < last_listed[item]:
                changed[item] = -1.0
                count += 1
        rewritten[day] = changed
    unpriced = 0.0
    equity = {record.day: record.equity for record in result.records}
    for item in result.delisted:
        if item.unpriced_day is not None and item.day in equity:
            unpriced = max(unpriced, float(item.value / equity[item.day]))
    missing = getattr(data, "missing_adjusted", {})
    period = [day for day in days if start <= day <= end]
    lo, hi = (period[0], period[-1]) if period else (start, end)
    missing_count = sum(
        bisect_right(list(skipped), hi) - bisect_left(list(skipped), lo) for skipped in missing.values()
    )
    return DelistingCheck(
        liquidation_buy_count=liquidation_count,
        liquidation_pnl=liquidation_pnl,
        gross_pnl=gross,
        rewritten_row_count=count,
        rewritten_daily_ic=daily_ic(table, rewritten) if count else None,
        missing_adjusted_share=missing_count / (universe_size * len(period)) if period else 0.0,
        unpriced_share=unpriced,
        capped_count=len(result.capped),
    )


def _persistence(table: PredictionTable, days: Sequence[date]) -> float:
    correlations = []
    for before, after in pairwise(days):
        one, other = table.days[before], table.days[after]
        common = [item for item in other if item in one]
        correlation = _pearson([one[item] for item in common], [other[item] for item in common])
        if correlation is not None:
            correlations.append(correlation)
    return statistics.fmean(correlations) if correlations else 0.0


def _ranks(values: Sequence[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda index: values[index])
    ranks = [0.0] * len(values)
    position = 0
    while position < len(order):
        stop = position
        while stop + 1 < len(order) and values[order[stop + 1]] == values[order[position]]:
            stop += 1
        for index in order[position : stop + 1]:
            ranks[index] = (position + stop) / 2
        position = stop + 1
    return ranks


def _spearman(one: Sequence[float], other: Sequence[float]) -> float | None:
    return _pearson(_ranks(one), _ranks(other))


def _pearson(one: Sequence[float], other: Sequence[float]) -> float | None:
    if len(one) < 2:
        return None
    one_mean, other_mean = statistics.fmean(one), statistics.fmean(other)
    x = [value - one_mean for value in one]
    y = [value - other_mean for value in other]
    denominator = math.sqrt(math.sumprod(x, x) * math.sumprod(y, y))
    return None if denominator == 0 else math.sumprod(x, y) / denominator
