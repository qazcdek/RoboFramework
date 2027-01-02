"""지수에 대한 베타: 종목 일수익률을 지수 일수익률에 회귀한 기울기.

@doc: knowledge/semantic/design/Features.md#105-지수에-대한-베타
"""

import math
from types import MappingProxyType

from .history import StockHistory
from .parts import DataKind, Parameters, ParameterSpec, StockFeature, register_part

_MAX_DAYS = 1000
# 1년의 일봉. 보통의 베타 추정에 흔히 쓰는 길이다(Portfolio.md 13.3).
BETA_DAYS = 252
BETA_INDEX = "KOSPI200"


def _index_name(value: str) -> str:
    if not value or not all("A" <= char <= "Z" or char.isdigit() for char in value):
        raise ValueError(f"must be an index name like KOSPI200, got {value!r}")
    return value


class BetaToIndex(StockFeature):
    """마지막 days일 가운데 종목과 지수의 일수익률이 함께 있는 날로 구한 cov ÷ var(지수).

    짝이 days의 3분의 2(올림)보다 적거나 지수의 분산이 0이면 None이다.

    @doc: knowledge/semantic/design/Features.md#105-지수에-대한-베타
    @doc: knowledge/semantic/design/Portfolio.md#135-다른-역할에-필요한-것
    """

    name = "beta"
    data = frozenset({DataKind.DAILY_BARS, DataKind.INDEX_CLOSES})
    parameters = MappingProxyType(
        {
            "days": ParameterSpec(type=int, minimum=3, maximum=_MAX_DAYS, default=BETA_DAYS),
            "index": ParameterSpec(type=str, to_canonical=_index_name, default=BETA_INDEX),
        }
    )

    def indexes(self, params: Parameters) -> tuple[str, ...]:
        """설정값 index의 지수 하나."""
        return (str(params["index"]),)

    def column(self, params: Parameters) -> str:
        """지수와 기간이 든 이름. 예: beta_kospi200_252d."""
        return f"beta_{str(params['index']).lower()}_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """첫 수익률의 앞 거래일 하루를 더한다."""
        return int(params["days"]) + 1

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """짝지은 일수익률의 최소제곱 기울기."""
        days = int(params["days"])
        closes = history.closes[-(days + 1):]
        index = history.market.index_returns(str(params["index"]), days)
        pairs = [
            (closes[k + 1] / closes[k] - 1, market)
            for k, market in enumerate(index)
            if market is not None and closes[k] is not None and closes[k + 1] is not None
        ]
        if 3 * len(pairs) < 2 * days:
            return None
        stock_mean = math.fsum(stock for stock, _ in pairs) / len(pairs)
        market_mean = math.fsum(market for _, market in pairs) / len(pairs)
        variance = math.fsum((market - market_mean) ** 2 for _, market in pairs)
        if variance <= 0:
            return None
        covariance = math.fsum(
            (stock - stock_mean) * (market - market_mean) for stock, market in pairs
        )
        return covariance / variance


register_part(BetaToIndex())
