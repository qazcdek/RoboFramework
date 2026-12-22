"""목표 비중을 정수 주식 수와 매매 수량으로 바꾸는 배분 계산.

@doc: knowledge/semantic/design/Allocation.md#4-자금-배분
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from decimal import ROUND_FLOOR, ROUND_HALF_EVEN, Decimal, getcontext, localcontext
from types import MappingProxyType

from roboframework._native import allocate_shares
from roboframework.market import Currency, Instrument, require_decimal
from roboframework.models import TargetWeights

from .costs import CostModel, RateCostModel, TradeSide, ZeroCostModel

# 비중(최대 28자리)과 평가 금액의 곱이 반올림되지 않을 만큼 넉넉한 자릿수다.
_PRECISION = 60
_DEFAULT_SKIP_THRESHOLD = Decimal("0.005")


@dataclass(frozen=True, slots=True, kw_only=True)
class Allocation:
    """배분 결과: 매매 뒤 주식 수, 매매 수량, 예상 비용의 합, 매매 뒤 현금, 미수 금액.

    @doc: knowledge/semantic/design/Allocation.md#41-allocation
    """

    target_shares: Mapping[Instrument, int]
    trades: Mapping[Instrument, int]
    total_cost: Decimal
    cash: Mapping[Currency, Decimal]
    unpaid: Decimal

    def __post_init__(self) -> None:
        shares = _copy_quantities(self.target_shares, "target_shares")
        if any(quantity <= 0 for quantity in shares.values()):
            raise ValueError("target_shares must hold only positive quantities")
        trades = _copy_quantities(self.trades, "trades")
        if any(quantity == 0 for quantity in trades.values()):
            raise ValueError("trades must not hold zero quantities")
        if require_decimal(self.total_cost, "total_cost") < 0:
            raise ValueError(f"total_cost must not be negative, got {self.total_cost}")
        cash = _copy_cash(self.cash)
        if Currency.KRW not in cash:
            raise ValueError("cash must include KRW")
        if require_decimal(self.unpaid, "unpaid") != max(-cash[Currency.KRW], Decimal(0)):
            raise ValueError("unpaid must be the absolute value of negative KRW cash, else 0")
        if self.unpaid > 0 and (trades or self.total_cost != 0):
            raise ValueError("no trade and no cost are allowed while KRW cash is unpaid")
        object.__setattr__(self, "target_shares", MappingProxyType(shares))
        object.__setattr__(self, "trades", MappingProxyType(trades))
        object.__setattr__(self, "cash", MappingProxyType(cash))


def allocate(
    *,
    target: TargetWeights,
    holdings: Mapping[Instrument, int],
    cash: Mapping[Currency, Decimal],
    prices: Mapping[Instrument, Decimal],
    cost_model: CostModel,
    skip_threshold: Decimal = _DEFAULT_SKIP_THRESHOLD,
    kept: Collection[Instrument] = frozenset(),
) -> Allocation:
    """목표 비중을 주식 수와 매매 수량으로 바꾼다.

    @doc: knowledge/semantic/design/Allocation.md#42-allocate
    @doc: knowledge/semantic/design/Allocation.md#43-계산-순서
    """
    if not isinstance(target, TargetWeights):
        raise TypeError(f"target must be TargetWeights, got {type(target).__name__}")
    held = _copy_quantities(holdings, "holdings")
    if any(quantity < 0 for quantity in held.values()):
        raise ValueError("holdings must not be negative")
    balances = _copy_cash(cash)
    quotes = _copy_prices(prices)
    if not isinstance(cost_model, CostModel):
        raise TypeError(f"cost_model must be CostModel, got {type(cost_model).__name__}")
    if not 0 <= require_decimal(skip_threshold, "skip_threshold") <= 1:
        raise ValueError(f"skip_threshold must be in [0, 1], got {skip_threshold}")
    unchanged = _require_kept(kept)
    _require_allocatable_target(target)
    instruments = _instruments_to_allocate(target, held)
    missing = [instrument.symbol for instrument in instruments if instrument not in quotes]
    if missing:
        raise ValueError(f"prices are missing for {', '.join(missing)}")
    # 부른 쪽 문맥의 반올림을 Rust 경로가 따를 수 없으므로 HALF_EVEN일 때만 넘긴다.
    native = type(cost_model) in (RateCostModel, ZeroCostModel) and (
        getcontext().rounding == ROUND_HALF_EVEN
    )
    with localcontext() as context:
        context.prec = _PRECISION
        if balances.get(Currency.KRW, Decimal(0)) < 0:
            return _hold_while_unpaid(held, balances, instruments)
        if native:
            return _rebalance_natively(
                target, held, balances, quotes, instruments, cost_model, skip_threshold, unchanged
            )
        return _rebalance(
            target, held, balances, quotes, instruments, cost_model, skip_threshold, unchanged
        )


def _copy_quantities(value: object, name: str) -> dict[Instrument, int]:
    copied: dict[Instrument, int] = {}
    for instrument, quantity in _require_mapping(value, name).items():
        if not isinstance(instrument, Instrument):
            raise TypeError(f"{name} keys must be Instrument, got {type(instrument).__name__}")
        # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 수량으로 섞이지 않는다.
        if isinstance(quantity, bool) or not isinstance(quantity, int):
            raise TypeError(f"{name} values must be int, got {type(quantity).__name__}")
        copied[instrument] = quantity
    return copied


def _copy_cash(value: object) -> dict[Currency, Decimal]:
    copied: dict[Currency, Decimal] = {}
    for currency, amount in _require_mapping(value, "cash").items():
        if not isinstance(currency, Currency):
            raise TypeError(f"cash keys must be Currency, got {type(currency).__name__}")
        copied[currency] = require_decimal(amount, f"cash of {currency}")
    return copied


def _copy_prices(value: object) -> dict[Instrument, Decimal]:
    copied: dict[Instrument, Decimal] = {}
    for instrument, price in _require_mapping(value, "prices").items():
        if not isinstance(instrument, Instrument):
            raise TypeError(f"prices keys must be Instrument, got {type(instrument).__name__}")
        if require_decimal(price, f"price of {instrument.symbol}") <= 0:
            raise ValueError(f"price of {instrument.symbol} must be positive, got {price}")
        copied[instrument] = price
    return copied


def _require_kept(value: object) -> frozenset[Instrument]:
    if not isinstance(value, Collection) or isinstance(value, str):
        raise TypeError(f"kept must be a collection, got {type(value).__name__}")
    for instrument in value:
        if not isinstance(instrument, Instrument):
            raise TypeError(f"kept must hold Instrument, got {type(instrument).__name__}")
    return frozenset(value)


def _require_mapping(value: object, name: str) -> Mapping:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} must be a mapping, got {type(value).__name__}")
    return value


def _is_allocatable(instrument: Instrument) -> bool:
    return instrument.currency is Currency.KRW and not instrument.asset_class.is_derivative


def _require_allocatable_target(target: TargetWeights) -> None:
    for instrument, weight in target.weights.items():
        if weight == 0:
            continue
        if instrument.currency is not Currency.KRW:
            raise ValueError(f"{instrument.symbol} is not traded in KRW; only KRW is supported")
        if instrument.asset_class.is_derivative:
            raise ValueError(f"{instrument.symbol} is a derivative; only shares are supported")
    for currency, weight in target.cash.items():
        if currency is not Currency.KRW and weight > 0:
            raise ValueError(f"cash weight of {currency} must be 0; only KRW is supported")


def _instruments_to_allocate(
    target: TargetWeights, held: Mapping[Instrument, int]
) -> list[Instrument]:
    # 원화가 아닌 종목과 옵션·선물의 보유는 배분 대상이 아니므로 그대로 두고 가격도 묻지 않는다.
    instruments = [instrument for instrument, weight in target.weights.items() if weight > 0]
    chosen = set(instruments)
    instruments += [
        i for i, quantity in held.items() if quantity > 0 and i not in chosen and _is_allocatable(i)
    ]
    return instruments


def _hold_while_unpaid(
    held: Mapping[Instrument, int],
    balances: Mapping[Currency, Decimal],
    instruments: list[Instrument],
) -> Allocation:
    shares = {i: held.get(i, 0) for i in instruments}
    return Allocation(
        target_shares={i: quantity for i, quantity in shares.items() if quantity > 0},
        trades={},
        total_cost=Decimal(0),
        cash=dict(balances),
        unpaid=-balances[Currency.KRW],
    )


def _rebalance(
    target: TargetWeights,
    held: Mapping[Instrument, int],
    balances: Mapping[Currency, Decimal],
    prices: Mapping[Instrument, Decimal],
    instruments: list[Instrument],
    cost_model: CostModel,
    skip_threshold: Decimal,
    kept: frozenset[Instrument],
) -> Allocation:
    krw = balances.get(Currency.KRW, Decimal(0))
    value = krw + sum((held.get(i, 0) * prices[i] for i in instruments), Decimal(0))
    deltas: dict[Instrument, int] = {}
    for instrument in instruments:
        holding = held.get(instrument, 0)
        # 그대로 둘 종목은 시가에서 비중이 달라졌어도 되돌리지 않는다.
        if instrument in kept and holding > 0:
            deltas[instrument] = 0
            continue
        weight = target.weights.get(instrument, Decimal(0))
        shares = _desired_shares(weight, holding, prices[instrument], value, skip_threshold)
        deltas[instrument] = shares - holding
    sells = {i: -delta for i, delta in deltas.items() if delta < 0}
    budget, sell_cost = _sell(sells, prices, cost_model, krw)
    wanted = {i: delta for i, delta in deltas.items() if delta > 0}
    buys, spent, buy_cost = _buy(wanted, prices, cost_model, budget)
    trades = {i: -quantity for i, quantity in sells.items()} | buys
    final = {i: held.get(i, 0) + trades.get(i, 0) for i in instruments}
    return Allocation(
        target_shares={i: quantity for i, quantity in final.items() if quantity > 0},
        trades=trades,
        total_cost=sell_cost + buy_cost,
        cash={**balances, Currency.KRW: budget - spent},
        unpaid=Decimal(0),
    )


def _rebalance_natively(
    target: TargetWeights,
    held: Mapping[Instrument, int],
    balances: Mapping[Currency, Decimal],
    prices: Mapping[Instrument, Decimal],
    instruments: list[Instrument],
    cost_model: CostModel,
    skip_threshold: Decimal,
    kept: frozenset[Instrument],
) -> Allocation:
    """_rebalance와 같은 계산을 종목 번호로 allocate_shares(Rust나 대체 구현)에 맡긴다."""
    holdings = [held.get(i, 0) for i in instruments]
    costs = None
    if isinstance(cost_model, RateCostModel):
        costs = (cost_model.buy_fee_rate, cost_model.sell_fee_rate, cost_model.sell_tax_rate)
    found, total_cost, krw = allocate_shares(
        _PRECISION,
        balances.get(Currency.KRW, Decimal(0)),
        holdings,
        [prices[i] for i in instruments],
        [target.weights.get(i, Decimal(0)) for i in instruments],
        [i in kept for i in instruments],
        skip_threshold,
        costs,
    )
    trades = {instruments[index]: delta for index, delta in found}
    final = {i: holding + trades.get(i, 0) for i, holding in zip(instruments, holdings, strict=True)}
    return Allocation(
        target_shares={i: quantity for i, quantity in final.items() if quantity > 0},
        trades=trades,
        total_cost=total_cost,
        cash={**balances, Currency.KRW: krw},
        unpaid=Decimal(0),
    )


def _desired_shares(
    weight: Decimal, holding: int, price: Decimal, value: Decimal, skip_threshold: Decimal
) -> int:
    if weight == 0:
        return 0
    target_amount = weight * value
    # 비중으로 나누지 않고 금액으로 비교해 기준값 경계가 반올림으로 흔들리지 않게 한다.
    if abs(target_amount - holding * price) < skip_threshold * value:
        return holding
    return int(target_amount // price)


def _sell(
    sells: Mapping[Instrument, int],
    prices: Mapping[Instrument, Decimal],
    cost_model: CostModel,
    krw: Decimal,
) -> tuple[Decimal, Decimal]:
    budget = krw
    total_cost = Decimal(0)
    for instrument, quantity in sells.items():
        price = prices[instrument]
        cost = cost_model.estimate(
            side=TradeSide.SELL, instrument=instrument, quantity=quantity, price=price
        )
        budget += quantity * price - cost
        total_cost += cost
    if budget < 0:
        raise ValueError(f"sell costs exceed sell proceeds and KRW cash by {-budget}")
    return budget, total_cost


def _buy(
    wanted: Mapping[Instrument, int],
    prices: Mapping[Instrument, Decimal],
    cost_model: CostModel,
    budget: Decimal,
) -> tuple[dict[Instrument, int], Decimal, Decimal]:
    needs = {i: _outlay(cost_model, i, q, prices[i]) for i, q in wanted.items()}
    total_need = sum(needs.values(), Decimal(0))
    if total_need <= budget:
        bought = dict(wanted)
    else:
        bought = {}
        for instrument, need in needs.items():
            # 내림으로 나눠 매수마다의 예산을 더해도 매수 예산을 넘지 않게 한다.
            with localcontext() as context:
                context.rounding = ROUND_FLOOR
                share = budget * need / total_need
            bought[instrument] = _largest_affordable(
                cost_model, instrument, prices[instrument], wanted[instrument], share
            )
    bought = {i: quantity for i, quantity in bought.items() if quantity > 0}
    spent = Decimal(0)
    total_cost = Decimal(0)
    for instrument, quantity in bought.items():
        cost = _buy_cost(cost_model, instrument, quantity, prices[instrument])
        spent += quantity * prices[instrument] + cost
        total_cost += cost
    return bought, spent, total_cost


def _largest_affordable(
    cost_model: CostModel, instrument: Instrument, price: Decimal, limit: int, budget: Decimal
) -> int:
    # 예산 안에 드는 수량만 받아들이므로 비용이 수량에 단조롭지 않아도 예산을 넘지 않는다.
    low, high = 0, limit
    while low < high:
        middle = (low + high + 1) // 2
        if _outlay(cost_model, instrument, middle, price) <= budget:
            low = middle
        else:
            high = middle - 1
    return low


def _outlay(cost_model: CostModel, instrument: Instrument, quantity: int, price: Decimal) -> Decimal:
    return quantity * price + _buy_cost(cost_model, instrument, quantity, price)


def _buy_cost(cost_model: CostModel, instrument: Instrument, quantity: int, price: Decimal) -> Decimal:
    if quantity == 0:
        return Decimal(0)
    return cost_model.estimate(
        side=TradeSide.BUY, instrument=instrument, quantity=quantity, price=price
    )
