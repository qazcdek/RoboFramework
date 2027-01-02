"""주문 하나의 예상 수수료와 세금을 내는 비용 모델.

@doc: knowledge/semantic/design/Allocation.md#3-비용-모델
"""

import abc
import enum
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from roboframework.market import Instrument, require_decimal


class TradeSide(enum.StrEnum):
    """매매 방향.

    @doc: knowledge/semantic/design/Allocation.md#31-tradeside
    """

    BUY = "buy"
    SELL = "sell"


class CostModel(abc.ABC):
    """주문 하나의 예상 비용을 종목 통화의 Decimal로 내는 추상 클래스.

    @doc: knowledge/semantic/design/Allocation.md#32-costmodel
    """

    def estimate(
        self, *, side: TradeSide, instrument: Instrument, quantity: int, price: Decimal
    ) -> Decimal:
        """입력을 검사하고 구현의 비용을 검사해 돌려준다."""
        if not isinstance(side, TradeSide):
            raise TypeError(f"side must be TradeSide, got {type(side).__name__}")
        if not isinstance(instrument, Instrument):
            raise TypeError(f"instrument must be Instrument, got {type(instrument).__name__}")
        # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 수량으로 섞이지 않는다.
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise TypeError(f"quantity must be int, got {type(quantity).__name__}")
        if quantity <= 0:
            raise ValueError(f"quantity must be positive, got {quantity}")
        if require_decimal(price, "price") <= 0:
            raise ValueError(f"price must be positive, got {price}")
        cost = self._estimate(side=side, instrument=instrument, quantity=quantity, price=price)
        if not isinstance(cost, Decimal):
            raise TypeError(f"cost must be Decimal, got {type(cost).__name__}")
        if not cost.is_finite() or cost < 0:
            raise ValueError(f"cost must be finite and not negative, got {cost}")
        return cost

    def on(self, day: date) -> "CostModel":
        """그날 체결하는 주문의 비용을 낼 모델. 날짜와 관계없는 모델은 자기 자신이다.

        @doc: knowledge/semantic/design/Allocation.md#32-costmodel
        """
        return self

    @abc.abstractmethod
    def _estimate(
        self, *, side: TradeSide, instrument: Instrument, quantity: int, price: Decimal
    ) -> Decimal:
        """검사를 마친 주문 하나의 예상 비용."""


class ZeroCostModel(CostModel):
    """늘 비용 0을 내는 비용 모델.

    @doc: knowledge/semantic/design/Allocation.md#33-zerocostmodel
    """

    def _estimate(
        self, *, side: TradeSide, instrument: Instrument, quantity: int, price: Decimal
    ) -> Decimal:
        return Decimal(0)


@dataclass(frozen=True, kw_only=True)
class RateCostModel(CostModel):
    """거래 금액에 매수·매도 수수료율과 매도 세율을 곱하는 비용 모델.

    @doc: knowledge/semantic/design/Allocation.md#34-ratecostmodel
    """

    buy_fee_rate: Decimal
    sell_fee_rate: Decimal
    sell_tax_rate: Decimal

    def __post_init__(self) -> None:
        for name in ("buy_fee_rate", "sell_fee_rate", "sell_tax_rate"):
            rate = require_decimal(getattr(self, name), name)
            if not 0 <= rate < 1:
                raise ValueError(f"{name} must be in [0, 1), got {rate}")
        if self.sell_fee_rate + self.sell_tax_rate >= 1:
            raise ValueError("sell_fee_rate + sell_tax_rate must be less than 1")

    def _estimate(
        self, *, side: TradeSide, instrument: Instrument, quantity: int, price: Decimal
    ) -> Decimal:
        if side is TradeSide.BUY:
            rate = self.buy_fee_rate
        else:
            rate = self.sell_fee_rate + self.sell_tax_rate
        return quantity * price * rate
