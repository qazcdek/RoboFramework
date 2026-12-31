"""전환기(1~3개월)에 기존 모델과 새 모델의 목표 비중을 반반(기본 50:50)으로 합산하는 순수 함수들.

우열 비교 목적이 아니라 실전 교체 충격을 절반으로 줄이고 분산 효과를 얻기 위한 수단이다(E3278, S85).
계좌는 paper와 live 둘로 유지하고, 정수 주식 배분(`allocate`) 앞에서 비중을 합산한다.

@doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
"""

from dataclasses import dataclass
from datetime import date
from decimal import ROUND_DOWN, Decimal

from roboframework.market import Currency, Instrument, require_decimal
from roboframework.models import TargetWeights

# 목표 JSON과 같은 소수점 아래 12자리 내림 단위.
_WEIGHT_STEP = Decimal("0.000000000001")
# 1~3개월 전환기의 최대 길이(일).
MAX_TRANSITION_DAYS = 93
# 반반 분산 시 정수 주식 내림 왜곡이 커질 수 있다고 알리는 기준 총자산(원).
# @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
SMALL_ACCOUNT_WARNING_WON = Decimal(20_000_000)


@dataclass(frozen=True, slots=True, kw_only=True)
class TransitionWindow:
    """전환기 설정: 시작일, 종료일(최대 93일), 새 모델 비중 `new_share`(0과 1 사이).

    기간이 끝나도 저절로 100% 전환하거나 되돌리지 않고 사람이 결정한다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """

    start_day: date
    until_day: date
    new_share: Decimal = Decimal("0.5")

    def __post_init__(self) -> None:
        if type(self.start_day) is not date or type(self.until_day) is not date:
            raise TypeError("start_day and until_day must be date objects")
        span = (self.until_day - self.start_day).days
        if not 0 <= span <= MAX_TRANSITION_DAYS:
            raise ValueError(f"transition window must be 0..{MAX_TRANSITION_DAYS} days, got {span}")
        share = require_decimal(self.new_share, "new_share")
        if not Decimal(0) < share < Decimal(1):
            raise ValueError(f"new_share must be strictly between 0 and 1, got {share}")
        object.__setattr__(self, "new_share", share)

    @property
    def old_share(self) -> Decimal:
        """기존 모델 비중(`1 - new_share`)."""
        return Decimal(1) - self.new_share

    def is_active(self, day: date) -> bool:
        """day가 전환기 안인지."""
        return self.start_day <= day <= self.until_day


def small_account_warning(account_value_won: Decimal) -> str | None:
    """소액 계좌에서 반반 분산 시 정수 주식 내림 왜곡이 커질 수 있다는 경고. 막지는 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    value = require_decimal(account_value_won, "account_value_won")
    if value < 0:
        raise ValueError(f"account_value_won must be non-negative, got {value}")
    if value < SMALL_ACCOUNT_WARNING_WON:
        return (
            f"계좌 총자산({value:,}원)이 {SMALL_ACCOUNT_WARNING_WON:,}원 미만이라 "
            "반반 분산 시 정수 주식 내림 왜곡과 잔여 현금이 커질 수 있습니다"
        )
    return None


def canceled_share(
    current: TargetWeights,
    old: TargetWeights,
    new: TargetWeights,
    *,
    new_share: Decimal = Decimal("0.5"),
) -> Decimal:
    """현재 비중에서 기존·새 모델을 따로 옮길 때와 합산해 옮길 때 줄어드는 편도 회전 비중 합.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    share = require_decimal(new_share, "new_share")
    if not Decimal(0) < share < Decimal(1):
        raise ValueError(f"new_share must be strictly between 0 and 1, got {share}")
    old_share = Decimal(1) - share
    blended = blend_weights(old, new, new_share=share)
    instruments = set(current.weights) | set(old.weights) | set(new.weights)
    separate = sum(
        (
            old_share * abs(old.weights.get(item, Decimal(0)) - current.weights.get(item, Decimal(0)))
            + share * abs(new.weights.get(item, Decimal(0)) - current.weights.get(item, Decimal(0)))
            for item in instruments
        ),
        Decimal(0),
    )
    combined = sum(
        (abs(blended.weights.get(item, Decimal(0)) - current.weights.get(item, Decimal(0))) for item in instruments),
        Decimal(0),
    )
    return max(Decimal(0), separate - combined)


def blend_weights(
    old: TargetWeights,
    new: TargetWeights,
    *,
    new_share: Decimal = Decimal("0.5"),
    cash_currency: Currency = Currency.KRW,
) -> TargetWeights:
    """기존 모델과 새 모델의 목표 비중을 합산한다.

    종목 비중은 소수점 아래 12자리에서 내림하고, 남는 몫을 기준 통화 현금에 더해 합을 정확히 1로 맞춘다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    if old.as_of != new.as_of:
        raise ValueError(f"as_of must match: {old.as_of.isoformat()} != {new.as_of.isoformat()}")
    share = require_decimal(new_share, "new_share")
    if not Decimal(0) < share < Decimal(1):
        raise ValueError(f"new_share must be strictly between 0 and 1, got {share}")
    old_share = Decimal(1) - share

    instruments = sorted(set(old.weights) | set(new.weights), key=lambda item: (item.market.value, item.symbol))
    weights: dict[Instrument, Decimal] = {}
    for instrument in instruments:
        raw = old_share * old.weights.get(instrument, Decimal(0)) + share * new.weights.get(instrument, Decimal(0))
        floored = raw.quantize(_WEIGHT_STEP, rounding=ROUND_DOWN)
        if floored > 0:
            weights[instrument] = floored

    other_currencies = sorted((set(old.cash) | set(new.cash)) - {cash_currency}, key=lambda item: item.value)
    cash: dict[Currency, Decimal] = {}
    for currency in other_currencies:
        raw_cash = old_share * old.cash.get(currency, Decimal(0)) + share * new.cash.get(currency, Decimal(0))
        floored_cash = raw_cash.quantize(_WEIGHT_STEP, rounding=ROUND_DOWN)
        if floored_cash > 0:
            cash[currency] = floored_cash

    residual = Decimal(1) - sum((*weights.values(), *cash.values()), Decimal(0))
    if residual < 0:
        raise ValueError(f"blended weights exceed 1 by {-residual}")
    if residual > 0 or not cash:
        cash[cash_currency] = residual
    return TargetWeights(as_of=old.as_of, weights=weights, cash=cash)
