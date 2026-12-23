"""운용 층의 결정 시점에 넣는 시장 상태 셋과, 포트폴리오마다의 놀람.

@doc: knowledge/semantic/design/Backtest.md#6151-시장-상태와-놀람
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

from roboframework.market import Instrument
from roboframework.models import MarketState

from .market_data import MissingIndexError, PastMarketData
from .portfolio_report import _outlook, instrument_key

_YEAR_DAYS = 252
DEFAULT_MARKET_INDEX = "KOSPI200"


def measure_market_state(
    data: PastMarketData,
    *,
    index: str | None = DEFAULT_MARKET_INDEX,
    volatility_days: int = 20,
    trend_days: int = 120,
    correlation_days: int = 60,
    rank_size: int = 200,
    rank_days: int = 60,
) -> MarketState:
    """그날(data.last_day) 장 마감까지의 지수 변동성, 장기 추세, 순위 종목의 평균 상관.

    index가 None이거나 그 지수가 없으면 지수의 두 값은 None이다.

    @doc: knowledge/semantic/design/Backtest.md#6151-시장-상태와-놀람
    """
    if not isinstance(data, PastMarketData):
        raise TypeError(f"data must be PastMarketData, got {type(data).__name__}")
    for value, name in (
        (volatility_days, "volatility_days"),
        (trend_days, "trend_days"),
        (correlation_days, "correlation_days"),
        (rank_size, "rank_size"),
        (rank_days, "rank_days"),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer, got {value!r}")
    returns = None if index is None else _index_returns(data, index, max(volatility_days, trend_days))
    return MarketState(
        index_volatility=None if returns is None else _volatility(returns[-volatility_days:], volatility_days),
        trend=None if returns is None else _trend(returns[-trend_days:], trend_days),
        average_correlation=_average_correlation(data, correlation_days, rank_size, rank_days),
    )


def measure_surprise(
    lines: Sequence[Mapping[str, Any]],
    predictions: Mapping[date, Mapping[Instrument, float]] | None,
    *,
    horizon_days: int,
    days: int = 20,
) -> tuple[float, float] | None:
    """마지막 days거래일마다 net_return − 그 전날의 premium_per_day의 평균과 표본 표준편차.

    전날의 예측이 없거나 예측이 있는 종목을 담지 않은 날은 뺀다. 남은 날이 둘보다 적거나
    예측이 없으면 None이다.

    @doc: knowledge/semantic/design/Backtest.md#6151-시장-상태와-놀람
    """
    if predictions is None:
        return None
    values = []
    tail = list(lines[-days - 1 :])
    for before, line in zip(tail, tail[1:], strict=False):
        rows = predictions.get(date.fromisoformat(str(before["day"])))
        if not rows:
            continue
        premium = {instrument_key(item): value for item, value in rows.items()}
        expected = _outlook(before["holdings"], premium, horizon_days)["premium_per_day"]
        if expected is None:
            continue
        values.append(float(line["net_return"]) - expected)
    if len(values) < 2:
        return None
    return math.fsum(values) / len(values), statistics.stdev(values)


def _index_returns(data: PastMarketData, index: str, count: int) -> list[float] | None:
    """마지막 count개 지수 일수익률. 하나라도 낼 수 없으면 None."""
    days = data.trading_days()
    if len(days) < count + 1:
        return None
    try:
        closes = data.index_closes([index], count + 1)[index]
    except MissingIndexError:
        return None
    values = [closes.get(day) for day in days[-count - 1 :]]
    if any(value is None for value in values):
        return None
    return [float(after / before) - 1 for before, after in zip(values, values[1:], strict=False)]


def _volatility(returns: Sequence[float], days: int) -> float | None:
    value = math.sqrt(_YEAR_DAYS / days * math.fsum(item * item for item in returns))
    return value if value > 0 else None


def _trend(returns: Sequence[float], days: int) -> float | None:
    """ln(I ÷ days일 평균) ÷ (σ × √days). 그날 지수를 1로 두고 지난 지수를 되짚는다."""
    if days < 3 or any(value <= -1 for value in returns):
        return None
    logs = [math.log1p(value) for value in returns[-(days - 1) :]]
    levels, total = [1.0], 0.0
    for value in reversed(logs):
        total += value
        levels.append(math.exp(-total))
    spread = statistics.stdev(returns)
    if spread == 0:
        return None
    return -math.log(math.fsum(levels) / len(levels)) / (spread * math.sqrt(days))


def _average_correlation(
    data: PastMarketData, days: int, size: int, rank_days: int
) -> float | None:
    """그날 순위 종목의 days일 일수익률로 구한 종목 쌍 상관의 평균(같은 비중)."""
    count = max(days + 1, rank_days)
    if days < 3 or len(data.trading_days()) < count:
        return None
    window = data.trading_days()[-count:]
    ranked_days, path_days = set(window[-rank_days:]), window[-days - 1 :]
    rows = {}
    ranked = []
    for instrument, item in data.daily_series(count).items():
        # 상장 전이나 폐지 뒤의 날은 행이 없어 날짜로 맞춘다.
        row = {day: (close, volume, factor) for day, close, volume, factor in zip(
            item.days, item.closes, item.volumes, item.share_factors, strict=True
        )}
        if row.get(window[-1], (None,))[0] is None:
            continue
        traded = math.fsum(
            close * volume
            for day, (close, volume, _) in row.items()
            if day in ranked_days and close is not None and volume is not None
        )
        rows[instrument] = row
        ranked.append((-traded, instrument.symbol, instrument))
    ranked.sort(key=lambda entry: (entry[0], entry[1]))
    paths = []
    for _, _, instrument in ranked[:size]:
        row = rows[instrument]
        path = []
        for before, after in zip(path_days, path_days[1:], strict=False):
            first, second = row.get(before, (None,)), row.get(after, (None, None, None))
            if first[0] is None or second[0] is None:
                break
            path.append(second[0] * float(second[2]) / first[0] - 1)
        if len(path) == days:
            paths.append(path)
    if len(paths) < 2:
        return None
    weight = 1 / len(paths)
    spreads = [statistics.stdev(path) for path in paths]
    basket = statistics.stdev([math.fsum(path[k] for path in paths) * weight for k in range(days)])
    own = math.fsum((weight * spread) ** 2 for spread in spreads)
    bottom = math.fsum(weight * spread for spread in spreads) ** 2 - own
    return (basket**2 - own) / bottom if bottom > 0 else None
