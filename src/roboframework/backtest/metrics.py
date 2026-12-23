"""날짜별 백테스트 결과에서 성과 지표를 계산한다.

@doc: knowledge/semantic/design/Backtest.md#3-성과-지표
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from itertools import groupby, pairwise
from types import MappingProxyType

from roboframework.market import Instrument, require_decimal

_DEFAULT_ANNUALIZATION = 252
_FITNESS_TURNOVER_FLOOR = 0.125
_BPS = 10000
# 이보다 작은 표준편차는 반올림 오차로 본다.
_NO_VARIATION = 1e-12
# 점이 둘이면 상관계수가 값과 관계없이 1이나 -1이다.
_MIN_CORRELATION_DAYS = 3


@dataclass(frozen=True, slots=True, kw_only=True)
class DailyRecord:
    """거래일 하루의 백테스트 결과.

    @doc: knowledge/semantic/design/Backtest.md#31-dailyrecord
    """

    day: date
    equity: Decimal
    cash: Decimal
    buy_amount: Decimal
    sell_amount: Decimal
    weights: Mapping[Instrument, Decimal]
    index_value: Decimal

    def __post_init__(self) -> None:
        _require_day(self.day, "day")
        _require_positive(self.equity, "equity")
        require_decimal(self.cash, "cash")
        for name in ("buy_amount", "sell_amount"):
            if require_decimal(getattr(self, name), name) < 0:
                raise ValueError(f"{name} must not be negative")
        if not isinstance(self.weights, Mapping):
            raise TypeError(f"weights must be a mapping, got {type(self.weights).__name__}")
        weights = dict(self.weights)
        for instrument, weight in weights.items():
            if not isinstance(instrument, Instrument):
                raise TypeError(f"weights keys must be Instrument, got {type(instrument).__name__}")
            _require_positive(weight, f"weight of {instrument.symbol}")
        object.__setattr__(self, "weights", MappingProxyType(weights))
        _require_positive(self.index_value, "index_value")


@dataclass(frozen=True, slots=True, kw_only=True)
class PerformanceMetrics:
    """한 기간의 성과 지표. 계산할 수 없는 지표는 None이다.

    @doc: knowledge/semantic/design/Backtest.md#33-지표-정의
    """

    annual_return: float
    cagr: float | None
    sharpe: float | None
    information_ratio: float | None
    turnover: float
    fitness: float | None
    max_drawdown: float
    margin_bps: float | None
    average_holdings: float
    average_cash_ratio: float
    max_weight: float


@dataclass(frozen=True, slots=True, kw_only=True)
class CostEffect:
    """비용을 뺀 수익과 빼기 전 수익, 한 해 비용.

    @doc: knowledge/semantic/design/Backtest.md#37-비용의-크기
    """

    total_return: float
    gross_return: float
    annual_cost: float


def compute_metrics(
    records: Sequence[DailyRecord],
    *,
    initial_equity: Decimal,
    initial_index: Decimal,
    annualization: int = _DEFAULT_ANNUALIZATION,
) -> PerformanceMetrics:
    """한 기간의 성과 지표를 계산한다.

    @doc: knowledge/semantic/design/Backtest.md#34-compute_metrics
    """
    _require_inputs(records, initial_equity, initial_index)
    require_annualization(annualization)
    equities = [initial_equity, *(record.equity for record in records)]
    returns = _simple_returns(equities)
    excess = list(
        excess_returns(
            records, initial_equity=initial_equity, initial_index=initial_index
        ).values()
    )
    annual_return = statistics.fmean(returns) * annualization
    sharpe = _annualized_ratio(returns, annualization)
    turnover = _mean_turnover(records, equities)
    return PerformanceMetrics(
        annual_return=annual_return,
        cagr=_cagr(equities, annualization),
        sharpe=sharpe,
        information_ratio=_annualized_ratio(excess, annualization),
        turnover=turnover,
        fitness=_fitness(sharpe, annual_return, turnover),
        max_drawdown=_max_drawdown(equities),
        margin_bps=_margin_bps(records, initial_equity),
        average_holdings=statistics.fmean(len(record.weights) for record in records),
        average_cash_ratio=statistics.fmean(
            float(record.cash / record.equity) for record in records
        ),
        max_weight=float(
            max((weight for record in records for weight in record.weights.values()), default=0)
        ),
    )


def compute_yearly_metrics(
    records: Sequence[DailyRecord],
    *,
    initial_equity: Decimal,
    initial_index: Decimal,
    annualization: int = _DEFAULT_ANNUALIZATION,
) -> Mapping[int, PerformanceMetrics]:
    """기록을 연도로 나눠 연도마다 성과 지표를 계산한다.

    @doc: knowledge/semantic/design/Backtest.md#35-compute_yearly_metrics
    """
    _require_inputs(records, initial_equity, initial_index)
    table: dict[int, PerformanceMetrics] = {}
    equity, index = initial_equity, initial_index
    for year, group in groupby(records, key=lambda record: record.day.year):
        in_year = list(group)
        table[year] = compute_metrics(
            in_year, initial_equity=equity, initial_index=index, annualization=annualization
        )
        equity, index = in_year[-1].equity, in_year[-1].index_value
    return MappingProxyType(table)


def measure_costs(
    records: Sequence[DailyRecord],
    costs: Mapping[date, Decimal],
    *,
    initial_equity: Decimal,
    annualization: int = _DEFAULT_ANNUALIZATION,
) -> CostEffect:
    """날짜별 비용이 수익을 얼마나 깎았는지 잰다.

    @doc: knowledge/semantic/design/Backtest.md#37-비용의-크기
    """
    _require_records(records)
    _require_positive(initial_equity, "initial_equity")
    require_annualization(annualization)
    if not costs.keys() <= {record.day for record in records}:
        raise ValueError("costs must be on the days of the records")
    if any(require_decimal(cost, "cost") < 0 for cost in costs.values()):
        raise ValueError("costs must not be negative")
    growth, shares = 1.0, []
    previous = initial_equity
    for record in records:
        cost = costs.get(record.day, Decimal(0))
        growth *= float((record.equity + cost) / previous)
        shares.append(float(cost / previous))
        previous = record.equity
    return CostEffect(
        total_return=float(records[-1].equity / initial_equity - 1),
        gross_return=growth - 1,
        annual_cost=statistics.fmean(shares) * annualization,
    )


def daily_returns(
    records: Sequence[DailyRecord], *, initial_equity: Decimal
) -> Mapping[date, float]:
    """날짜별 일수익률.

    @doc: knowledge/semantic/design/Backtest.md#36-채택-전략과의-상관
    """
    _require_records(records)
    _require_positive(initial_equity, "initial_equity")
    returns = _simple_returns([initial_equity, *(record.equity for record in records)])
    return MappingProxyType(
        {record.day: value for record, value in zip(records, returns, strict=True)}
    )


def excess_returns(
    records: Sequence[DailyRecord], *, initial_equity: Decimal, initial_index: Decimal
) -> Mapping[date, float]:
    """날짜별로 일수익률에서 지수 수익률을 뺀 값을 낸다.

    @doc: knowledge/semantic/design/Backtest.md#36-채택-전략과의-상관
    """
    _require_inputs(records, initial_equity, initial_index)
    returns = daily_returns(records, initial_equity=initial_equity)
    index_returns = _simple_returns([initial_index, *(record.index_value for record in records)])
    return MappingProxyType(
        {
            day: own - index
            for (day, own), index in zip(returns.items(), index_returns, strict=True)
        }
    )


def excess_correlation(
    candidate: Mapping[date, float], adopted: Mapping[date, float]
) -> float | None:
    """둘 다 있는 날짜의 초과수익으로 피어슨 상관계수를 잰다.

    @doc: knowledge/semantic/design/Backtest.md#36-채택-전략과의-상관
    """
    _require_daily_values(candidate, "candidate")
    _require_daily_values(adopted, "adopted")
    days = sorted(candidate.keys() & adopted.keys())
    if len(days) < _MIN_CORRELATION_DAYS:
        return None
    own = [candidate[day] for day in days]
    other = [adopted[day] for day in days]
    if min(statistics.stdev(own), statistics.stdev(other)) <= _NO_VARIATION:
        return None
    return max(-1.0, min(1.0, statistics.correlation(own, other)))


def _simple_returns(values: Sequence[Decimal]) -> list[float]:
    return [float(current / previous - 1) for previous, current in pairwise(values)]


def _annualized_ratio(values: Sequence[float], annualization: int) -> float | None:
    if len(values) < 2:
        return None
    deviation = statistics.stdev(values)
    if deviation <= _NO_VARIATION:
        return None
    return statistics.fmean(values) / deviation * math.sqrt(annualization)


def _cagr(equities: Sequence[Decimal], annualization: int) -> float | None:
    growth = float(equities[-1] / equities[0])
    try:
        return growth ** (annualization / (len(equities) - 1)) - 1
    except OverflowError:
        return None


def _mean_turnover(records: Sequence[DailyRecord], equities: Sequence[Decimal]) -> float:
    # equities는 시작 값이 앞에 하나 더 있어, 같은 위치의 값이 전날 총자산이다.
    return statistics.fmean(
        float((record.buy_amount + record.sell_amount) / 2 / previous)
        for record, previous in zip(records, equities[:-1], strict=True)
    )


def _fitness(sharpe: float | None, annual_return: float, turnover: float) -> float | None:
    if sharpe is None:
        return None
    return sharpe * math.sqrt(abs(annual_return) / max(turnover, _FITNESS_TURNOVER_FLOOR))


def _max_drawdown(equities: Sequence[Decimal]) -> float:
    peak = equities[0]
    worst = Decimal(0)
    for equity in equities:
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak)
    return float(worst)


def _margin_bps(records: Sequence[DailyRecord], initial_equity: Decimal) -> float | None:
    traded = sum((record.buy_amount + record.sell_amount for record in records), Decimal(0))
    if traded == 0:
        return None
    return float((records[-1].equity - initial_equity) / traded * _BPS)


def _require_inputs(records: object, initial_equity: object, initial_index: object) -> None:
    _require_records(records)
    _require_positive(initial_equity, "initial_equity")
    _require_positive(initial_index, "initial_index")


def _require_records(records: object) -> None:
    if not isinstance(records, Sequence):
        raise TypeError(f"records must be a sequence, got {type(records).__name__}")
    for record in records:
        if not isinstance(record, DailyRecord):
            raise TypeError(f"records must hold DailyRecord, got {type(record).__name__}")
    if not records:
        raise ValueError("records must not be empty")
    if any(later.day <= earlier.day for earlier, later in pairwise(records)):
        raise ValueError("records must be in strictly increasing day order")


def require_annualization(value: object) -> None:
    """연환산 계수가 0보다 큰 정수인지 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#34-compute_metrics
    """
    # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 계수로 섞이지 않는다.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"annualization must be int, got {type(value).__name__}")
    if value <= 0:
        raise ValueError(f"annualization must be positive, got {value}")


def _require_daily_values(values: object, name: str) -> None:
    if not isinstance(values, Mapping):
        raise TypeError(f"{name} must be a mapping, got {type(values).__name__}")
    for day, value in values.items():
        _require_day(day, f"{name} keys")
        if not isinstance(value, float):
            raise TypeError(f"{name} values must be float, got {type(value).__name__}")
        if not math.isfinite(value):
            raise ValueError(f"{name} values must be finite, got {value}")


def _require_day(value: object, name: str) -> None:
    # datetime은 date의 하위 클래스라서 따로 막아야 날짜에 시각이 섞이지 않는다.
    if not isinstance(value, date) or isinstance(value, datetime):
        raise TypeError(f"{name} must be date, got {type(value).__name__}")


def _require_positive(value: object, name: str) -> None:
    if require_decimal(value, name) <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
