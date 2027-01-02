"""목표 비중을 주식 수와 매매 수량으로 바꾸는 자금 배분.

@doc: knowledge/semantic/design/Allocation.md#2-패키지-구조
"""

from .allocator import Allocation, allocate
from .costs import CostModel, RateCostModel, TradeSide, ZeroCostModel
from .fx import (
    FxConversion,
    FxDirection,
    FxQuote,
    MultiCurrencyAllocation,
    allocate_multi_currency,
)
from .kis_costs import (
    BANKIS_ETF_FEE_RATE,
    BANKIS_STOCK_FEE_RATE,
    KisCostModel,
    KrxBoard,
    boards_from,
    sell_tax_rates,
    stock_sell_tax_rate,
)

__all__ = [
    "BANKIS_ETF_FEE_RATE",
    "BANKIS_STOCK_FEE_RATE",
    "Allocation",
    "CostModel",
    "FxConversion",
    "FxDirection",
    "FxQuote",
    "KisCostModel",
    "KrxBoard",
    "MultiCurrencyAllocation",
    "RateCostModel",
    "TradeSide",
    "ZeroCostModel",
    "allocate",
    "allocate_multi_currency",
    "boards_from",
    "sell_tax_rates",
    "stock_sell_tax_rate",
]
