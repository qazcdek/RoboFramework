"""장세 지표(시장 전체에 하나인 값)와, 장세 지표를 종목 지표와 곱한 값.

@doc: knowledge/semantic/design/Features.md#10-장세-지표
"""

import abc
import math
import statistics
from collections.abc import Sequence
from types import MappingProxyType

from .history import StockHistory
from .parts import (
    DataKind,
    Feature,
    Parameters,
    ParameterSpec,
    StockFeature,
    UniverseFeature,
    register_part,
)
from .windows import MAX_STALE_DAYS, RANK_DAYS

_MAX_DAYS = 1000
_YEAR_DAYS = 252


def _days(minimum: int) -> ParameterSpec:
    return ParameterSpec(type=int, minimum=minimum, maximum=_MAX_DAYS)


def _complete(values: Sequence[float | None]) -> list[float] | None:
    """모든 날의 값이 있을 때만 값의 목록."""
    if any(value is None for value in values):
        return None
    return [value for value in values if value is not None]


def _realized(returns: Sequence[float]) -> float:
    """연율로 바꾼 실현 변동성 √(252 ÷ n × Σ r²)."""
    return math.sqrt(_YEAR_DAYS / len(returns) * math.fsum(value * value for value in returns))


def _index_name(value: str) -> str:
    if not value or not all("A" <= char <= "Z" or char.isdigit() for char in value):
        raise ValueError(f"must be an index name like KOSPI200, got {value!r}")
    return value


# 지수의 이름. 기본은 KOSPI200이다(E580).
_INDEX = ParameterSpec(type=str, to_canonical=_index_name, default="KOSPI200")


def _index(history: StockHistory, params: Parameters, days: int) -> list[float] | None:
    return _complete(history.market.index_returns(str(params["index"]), days))


def _realized_volatility(history: StockHistory, params: Parameters, days: int) -> float | None:
    returns = _index(history, params, days)
    if returns is None:
        return None
    value = _realized(returns)
    return value if value > 0 else None


def _mean_dispersion(history: StockHistory, days: int) -> float | None:
    values = _complete(history.market.dispersion(days))
    if values is None:
        return None
    mean = math.fsum(values) / days
    return mean if mean > 0 else None


def _stock_volatility(history: StockHistory, days: int) -> float | None:
    values = history.daily_returns(days)
    if 3 * len(values) < 2 * days:
        return None
    return statistics.stdev(values)


def _product(market: float | None, stock: float | None) -> float | None:
    return None if market is None or stock is None else market * stock


class _UsesIndex(Feature):
    """지수 종가를 받는 부품. 설정값 index가 지수의 이름이다."""

    data = frozenset({DataKind.DAILY_BARS, DataKind.INDEX_CLOSES})

    def indexes(self, params: Parameters) -> tuple[str, ...]:
        """설정값 index의 지수 하나."""
        return (str(params["index"]),)


def _lower(params: Parameters) -> str:
    return str(params["index"]).lower()


class _MarketFeature(UniverseFeature):
    """그날 순위 종목으로 계산한 시장 전체의 값. 값을 낼 수 없는 날은 종목군이 빈다."""

    @abc.abstractmethod
    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """시장 전체의 값. 낼 수 없으면 None."""

    def is_ready(self, history: StockHistory, params: Parameters) -> bool:
        """시장의 값을 낼 수 있으면 참."""
        return self.value(history, params) is not None

    def compute(self, histories: Sequence[StockHistory], params: Parameters) -> float:
        """어느 종목에서 보아도 같은 시장의 값."""
        value = self.value(histories[0], params)
        if value is None:
            raise ValueError(f"{self.name}: no market value on this day")
        return value


class MarketTrend(_UsesIndex, _MarketFeature):
    """장기 추세: ln(지수 ÷ days일 평균) ÷ (volatility_days일 표준편차 × √days). 지수 종가로 계산한다.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "market_trend"
    parameters = MappingProxyType(
        {"days": _days(2), "volatility_days": _days(3), "index": _INDEX}
    )

    def column(self, params: Parameters) -> str:
        """지수와 두 기간이 든 이름."""
        return f"market_trend_{_lower(params)}_{params['days']}d_{params['volatility_days']}d"

    def window(self, params: Parameters) -> int:
        """긴 쪽 기간과 첫 수익률의 앞 거래일."""
        return max(params["days"], params["volatility_days"]) + 1

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """그날 지수를 1로 두고 지난 지수를 되짚는다."""
        days, spread_days = params["days"], params["volatility_days"]
        returns = _index(history, params, max(days, spread_days))
        if returns is None or any(value <= -1 for value in returns):
            return None
        logs = [math.log1p(value) for value in returns[-(days - 1) :]] if days > 1 else []
        # k일 전 지수의 로그 = −(그 뒤 k일의 로그 수익률의 합).
        levels, total = [1.0], 0.0
        for value in reversed(logs):
            total += value
            levels.append(math.exp(-total))
        spread = statistics.stdev(returns[-spread_days:])
        if spread == 0:
            return None
        return -math.log(math.fsum(levels) / len(levels)) / (spread * math.sqrt(days))


class MarketVolatility(_UsesIndex, _MarketFeature):
    """실현 변동성의 로그: ln(√(252 ÷ days × Σ r²)). 지수 종가로 계산한다.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "market_volatility"
    parameters = MappingProxyType({"days": _days(2), "index": _INDEX})

    def column(self, params: Parameters) -> str:
        """지수와 기간이 든 이름."""
        return f"market_volatility_{_lower(params)}_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """기간과 첫 수익률의 앞 거래일."""
        return params["days"] + 1

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """지수 일수익률로 계산한다."""
        value = _realized_volatility(history, params, params["days"])
        return None if value is None else math.log(value)


class VolatilityTrend(_UsesIndex, _MarketFeature):
    """변동성의 방향: ln(짧은 실현 변동성 ÷ 긴 실현 변동성). 지수 종가로 계산한다.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "volatility_trend"
    parameters = MappingProxyType(
        {"short_days": _days(2), "long_days": _days(3), "index": _INDEX}
    )

    def check_params(self, params: Parameters) -> None:
        """짧은 기간이 긴 기간보다 짧아야 한다."""
        if params["short_days"] >= params["long_days"]:
            raise ValueError("volatility_trend: short_days must be less than long_days")

    def column(self, params: Parameters) -> str:
        """지수와 두 기간이 든 이름."""
        return f"volatility_trend_{_lower(params)}_{params['short_days']}d_{params['long_days']}d"

    def window(self, params: Parameters) -> int:
        """긴 기간과 첫 수익률의 앞 거래일."""
        return params["long_days"] + 1

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """두 실현 변동성의 비의 로그."""
        short = _realized_volatility(history, params, params["short_days"])
        long = _realized_volatility(history, params, params["long_days"])
        return None if short is None or long is None else math.log(short / long)


class AverageCorrelation(_MarketFeature):
    """그날 순위 종목의 days일 일수익률로 구한 종목 쌍 상관의 평균.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "average_correlation"
    parameters = MappingProxyType({"days": _days(3)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"average_correlation_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """일수익률의 기준 가격과 순위 종목을 고르는 60일."""
        return max(params["days"] + MAX_STALE_DAYS + 1, RANK_DAYS)

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """기간 내내 일수익률이 있는 순위 종목으로 계산한다."""
        return history.market.average_correlation(params["days"])


class CrossDispersion(_MarketFeature):
    """횡단면 분산: 날마다의 CSAD를 days일 평균한 값의 로그.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "cross_dispersion"
    parameters = MappingProxyType({"days": _days(1)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"cross_dispersion_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """기간과 순위 종목을 고르는 60일."""
        return params["days"] + RANK_DAYS

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """평균의 로그."""
        value = _mean_dispersion(history, params["days"])
        return None if value is None else math.log(value)


class BreadthAboveAverage(_MarketFeature):
    """추세의 폭: 그날 순위 종목 가운데 종가가 days일 평균보다 높은 것의 비율.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "breadth_above_average"
    parameters = MappingProxyType({"days": _days(2)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"breadth_above_average_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """기간과 순위 종목을 고르는 60일 가운데 긴 것."""
        return max(params["days"], RANK_DAYS)

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """종가가 기간의 3분의 2 이상 있는 순위 종목으로 센다."""
        return history.market.share_above_average(params["days"])


class TurnoverHeat(_MarketFeature):
    """거래 과열: 순위 종목마다 ln(회전율)의 짧은 기간 평균 − 긴 기간 평균, 그 평균.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "turnover_heat"
    parameters = MappingProxyType({"short_days": _days(1), "long_days": _days(2)})

    def check_params(self, params: Parameters) -> None:
        """짧은 기간이 긴 기간보다 짧아야 한다."""
        if params["short_days"] >= params["long_days"]:
            raise ValueError("turnover_heat: short_days must be less than long_days")

    def column(self, params: Parameters) -> str:
        """두 기간이 든 이름."""
        return f"turnover_heat_{params['short_days']}d_{params['long_days']}d"

    def window(self, params: Parameters) -> int:
        """긴 기간과 순위 종목을 고르는 60일 가운데 긴 것."""
        return max(params["long_days"], RANK_DAYS)

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """주식 수가 그대로인 동안 회전율의 로그 변화와 같다."""
        return history.market.turnover_change(params["short_days"], params["long_days"])


class LimitBalance(_MarketFeature):
    """투기 열기: (상한가 − 하한가 종목 수) ÷ 종목 수의 days일 평균.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "limit_balance"
    parameters = MappingProxyType({"days": _days(1)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"limit_balance_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """기간과 순위 종목을 고르는 60일."""
        return params["days"] + RANK_DAYS

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """날마다 수익률이 ±29% 이상인 순위 종목을 센다."""
        values = _complete(history.market.limit_balance(params["days"]))
        return None if values is None else math.fsum(values) / params["days"]


class Concentration(_UsesIndex, _MarketFeature):
    """쏠림: (지수 일수익률 − 순위 종목 같은 비중 일수익률)의 days일 합.

    @doc: knowledge/semantic/design/Features.md#102-장세-지표
    """

    name = "concentration"
    parameters = MappingProxyType({"days": _days(1), "index": _INDEX})

    def column(self, params: Parameters) -> str:
        """지수와 기간이 든 이름."""
        return f"concentration_{_lower(params)}_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """기간과 순위 종목을 고르는 60일."""
        return params["days"] + RANK_DAYS

    def value(self, history: StockHistory, params: Parameters) -> float | None:
        """하루라도 둘 가운데 하나가 없으면 None."""
        index = _index(history, params, params["days"])
        equal = _complete(history.market.equal_weight_returns(params["days"]))
        if index is None or equal is None:
            return None
        return math.fsum(a - b for a, b in zip(index, equal, strict=True))


class VolatilityReturn(_UsesIndex, StockFeature):
    """지수의 실현 변동성(연율) × 이 종목의 days일 수익률.

    @doc: knowledge/semantic/design/Features.md#103-종목-지표와-곱한-네-쌍
    """

    name = "volatility_x_return"
    parameters = MappingProxyType({"market_days": _days(2), "days": _days(1), "index": _INDEX})

    def column(self, params: Parameters) -> str:
        """지수와 두 기간이 든 이름."""
        return f"volatility_{_lower(params)}_{params['market_days']}d_x_return_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """지수 쪽과 종목 쪽 가운데 긴 것."""
        return max(params["market_days"] + 1, params["days"] + MAX_STALE_DAYS + 1)

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """둘 가운데 하나라도 없으면 None."""
        market = _realized_volatility(history, params, params["market_days"])
        return _product(market, history.return_between(params["days"], 0))


class BearVarianceMomentum(_UsesIndex, StockFeature):
    """(지수의 market_days일 수익률 < 0) × 지수의 일간 분산 × 이 종목의 모멘텀.

    @doc: knowledge/semantic/design/Features.md#103-종목-지표와-곱한-네-쌍
    """

    name = "bear_variance_x_momentum"
    parameters = MappingProxyType(
        {"market_days": _days(3), "days": _days(1), "skip_days": _days(0), "index": _INDEX}
    )

    def check_params(self, params: Parameters) -> None:
        """건너뛰는 날이 전체보다 짧아야 한다."""
        if params["skip_days"] >= params["days"]:
            raise ValueError("bear_variance_x_momentum: skip_days must be less than days")

    def column(self, params: Parameters) -> str:
        """지수와 세 기간이 든 이름."""
        return (
            f"bear_variance_{_lower(params)}_{params['market_days']}d_x_return_{params['days']}d"
            f"_skip_{params['skip_days']}d"
        )

    def window(self, params: Parameters) -> int:
        """지수 쪽과 종목 쪽 가운데 긴 것."""
        return max(params["market_days"] + 1, params["days"] + MAX_STALE_DAYS + 1)

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """약세가 아니면 0이다."""
        returns = _index(history, params, params["market_days"])
        momentum = history.return_between(params["days"], params["skip_days"])
        if returns is None or momentum is None or any(value <= -1 for value in returns):
            return None
        bear = math.fsum(math.log1p(value) for value in returns) < 0
        return float(bear) * statistics.variance(returns) * momentum


class TurnoverHeatVolatility(StockFeature):
    """시장의 거래 과열 × 이 종목의 days일 변동성.

    @doc: knowledge/semantic/design/Features.md#103-종목-지표와-곱한-네-쌍
    """

    name = "turnover_heat_x_volatility"
    parameters = MappingProxyType(
        {"short_days": _days(1), "long_days": _days(2), "days": _days(3)}
    )

    def check_params(self, params: Parameters) -> None:
        """짧은 기간이 긴 기간보다 짧아야 한다."""
        if params["short_days"] >= params["long_days"]:
            raise ValueError("turnover_heat_x_volatility: short_days must be less than long_days")

    def column(self, params: Parameters) -> str:
        """세 기간이 든 이름."""
        return (
            f"turnover_heat_{params['short_days']}d_{params['long_days']}d"
            f"_x_volatility_{params['days']}d"
        )

    def window(self, params: Parameters) -> int:
        """시장 쪽과 종목 쪽 가운데 긴 것."""
        return max(params["long_days"], RANK_DAYS, params["days"] + MAX_STALE_DAYS + 1)

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """종목의 일수익률이 기간의 3분의 2보다 적으면 None."""
        market = history.market.turnover_change(params["short_days"], params["long_days"])
        return _product(market, _stock_volatility(history, params["days"]))


class DispersionMomentum(StockFeature):
    """시장의 횡단면 분산(CSAD의 market_days일 평균) × 이 종목의 모멘텀.

    @doc: knowledge/semantic/design/Features.md#103-종목-지표와-곱한-네-쌍
    """

    name = "dispersion_x_momentum"
    parameters = MappingProxyType(
        {"market_days": _days(1), "days": _days(1), "skip_days": _days(0)}
    )

    def check_params(self, params: Parameters) -> None:
        """건너뛰는 날이 전체보다 짧아야 한다."""
        if params["skip_days"] >= params["days"]:
            raise ValueError("dispersion_x_momentum: skip_days must be less than days")

    def column(self, params: Parameters) -> str:
        """세 기간이 든 이름."""
        return (
            f"dispersion_{params['market_days']}d_x_return_{params['days']}d"
            f"_skip_{params['skip_days']}d"
        )

    def window(self, params: Parameters) -> int:
        """시장 쪽과 종목 쪽 가운데 긴 것."""
        return max(params["market_days"] + RANK_DAYS, params["days"] + MAX_STALE_DAYS + 1)

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """둘 가운데 하나라도 없으면 None."""
        market = _mean_dispersion(history, params["market_days"])
        return _product(market, history.return_between(params["days"], params["skip_days"]))


for _part in (
    MarketTrend(),
    MarketVolatility(),
    VolatilityTrend(),
    AverageCorrelation(),
    CrossDispersion(),
    BreadthAboveAverage(),
    TurnoverHeat(),
    LimitBalance(),
    Concentration(),
    VolatilityReturn(),
    BearVarianceMomentum(),
    TurnoverHeatVolatility(),
    DispersionMomentum(),
):
    register_part(_part)
