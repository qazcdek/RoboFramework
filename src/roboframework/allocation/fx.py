"""원화·달러 다중 통화 배분과 단일 방향 환전 계산.

@doc: knowledge/semantic/design/Allocation.md#7-다중-통화환전-배분
"""

import enum
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from types import MappingProxyType

from roboframework.market import Currency, Instrument, require_aware, require_decimal, require_text
from roboframework.models import TargetWeights

from .allocator import (
    _DEFAULT_SKIP_THRESHOLD,
    _PRECISION,
    _buy,
    _copy_cash,
    _copy_prices,
    _copy_quantities,
    _desired_shares,
    _require_kept,
    _require_mapping,
)
from .costs import CostModel, TradeSide

_SUPPORTED_CURRENCIES = (Currency.KRW, Currency.USD)
_CURRENCY_UNITS = {Currency.KRW: Decimal("1"), Currency.USD: Decimal("0.01")}
_ZERO = Decimal(0)


class FxDirection(enum.StrEnum):
    """환전 방향.

    @doc: knowledge/semantic/design/Allocation.md#72-fxdirection과-fxconversion
    """

    KRW_TO_USD = "krw_to_usd"
    USD_TO_KRW = "usd_to_krw"


@dataclass(frozen=True, slots=True, kw_only=True)
class FxQuote:
    """명시적으로 넘기는 원·달러 환율과 양방향 스프레드율.

    @doc: knowledge/semantic/design/Allocation.md#71-fxquote
    """

    krw_per_usd: Decimal
    as_of: datetime
    source: str
    buy_usd_spread_rate: Decimal = _ZERO
    sell_usd_spread_rate: Decimal = _ZERO

    def __post_init__(self) -> None:
        if require_decimal(self.krw_per_usd, "krw_per_usd") <= 0:
            raise ValueError(f"krw_per_usd must be positive, got {self.krw_per_usd}")
        require_aware(self.as_of, "as_of")
        require_text(self.source, "source")
        for name in ("buy_usd_spread_rate", "sell_usd_spread_rate"):
            rate = require_decimal(getattr(self, name), name)
            if not 0 <= rate < 1:
                raise ValueError(f"{name} must be in [0, 1), got {rate}")

    def effective_buy_usd_rate(self) -> Decimal:
        """원화로 달러 1단위를 살 때 적용하는 실효 환율(KRW/USD).

        @doc: knowledge/semantic/design/Allocation.md#71-fxquote
        """
        with localcontext() as context:
            context.prec = _PRECISION
            return self.krw_per_usd * (Decimal(1) + self.buy_usd_spread_rate)

    def effective_sell_usd_rate(self) -> Decimal:
        """달러 1단위를 팔아 원화를 받을 때 적용하는 실효 환율(KRW/USD).

        @doc: knowledge/semantic/design/Allocation.md#71-fxquote
        """
        with localcontext() as context:
            context.prec = _PRECISION
            return self.krw_per_usd * (Decimal(1) - self.sell_usd_spread_rate)


@dataclass(frozen=True, slots=True, kw_only=True)
class FxConversion:
    """단일 방향 환전 한 건.

    @doc: knowledge/semantic/design/Allocation.md#72-fxdirection과-fxconversion
    """

    direction: FxDirection
    from_amount: Decimal
    to_amount: Decimal
    mid_rate: Decimal
    effective_rate: Decimal
    spread_cost_krw: Decimal

    def __post_init__(self) -> None:
        if not isinstance(self.direction, FxDirection):
            raise TypeError(f"direction must be FxDirection, got {type(self.direction).__name__}")
        for name in ("from_amount", "to_amount", "mid_rate", "effective_rate"):
            if require_decimal(getattr(self, name), name) <= 0:
                raise ValueError(f"{name} must be positive, got {getattr(self, name)}")
        if require_decimal(self.spread_cost_krw, "spread_cost_krw") < 0:
            raise ValueError(f"spread_cost_krw must not be negative, got {self.spread_cost_krw}")
        if self.direction is FxDirection.KRW_TO_USD and self.effective_rate < self.mid_rate:
            raise ValueError("KRW_TO_USD effective_rate must be >= mid_rate")
        if self.direction is FxDirection.USD_TO_KRW and self.effective_rate > self.mid_rate:
            raise ValueError("USD_TO_KRW effective_rate must be <= mid_rate")


@dataclass(frozen=True, slots=True, kw_only=True)
class MultiCurrencyAllocation:
    """원화·달러 다중 통화 배분 결과.

    @doc: knowledge/semantic/design/Allocation.md#73-multicurrencyallocation
    """

    target_shares: Mapping[Instrument, int]
    trades: Mapping[Instrument, int]
    fx_conversions: tuple[FxConversion, ...]
    costs: Mapping[Currency, Decimal]
    total_cost_krw: Decimal
    cash: Mapping[Currency, Decimal]
    total_value_krw: Decimal
    unpaid: Mapping[Currency, Decimal]

    def __post_init__(self) -> None:
        shares = _copy_quantities(self.target_shares, "target_shares")
        if any(quantity <= 0 for quantity in shares.values()):
            raise ValueError("target_shares must hold only positive quantities")
        trades = _copy_quantities(self.trades, "trades")
        if any(quantity == 0 for quantity in trades.values()):
            raise ValueError("trades must not hold zero quantities")
        if not isinstance(self.fx_conversions, tuple) or not all(
            isinstance(item, FxConversion) for item in self.fx_conversions
        ):
            raise TypeError("fx_conversions must be a tuple of FxConversion")
        costs = _copy_currency_amounts(self.costs, "costs")
        for currency in _SUPPORTED_CURRENCIES:
            if currency not in costs:
                raise ValueError(f"costs must include {currency}")
        if any(amount < 0 for amount in costs.values()):
            raise ValueError("costs must not be negative")
        if require_decimal(self.total_cost_krw, "total_cost_krw") < 0:
            raise ValueError(f"total_cost_krw must not be negative, got {self.total_cost_krw}")
        cash = _copy_cash(self.cash)
        for currency in _SUPPORTED_CURRENCIES:
            if currency not in cash:
                raise ValueError(f"cash must include {currency}")
        require_decimal(self.total_value_krw, "total_value_krw")
        unpaid = _copy_currency_amounts(self.unpaid, "unpaid")
        expected_unpaid = {
            currency: -cash[currency] for currency in _SUPPORTED_CURRENCIES if cash[currency] < 0
        }
        if unpaid != expected_unpaid:
            raise ValueError("unpaid must match negative KRW/USD cash balances")
        if unpaid and (
            trades
            or self.fx_conversions
            or any(amount != 0 for amount in costs.values())
            or self.total_cost_krw != 0
        ):
            raise ValueError("no trade, conversion, or cost is allowed while cash is unpaid")
        object.__setattr__(self, "target_shares", MappingProxyType(shares))
        object.__setattr__(self, "trades", MappingProxyType(trades))
        object.__setattr__(self, "costs", MappingProxyType(costs))
        object.__setattr__(self, "cash", MappingProxyType(cash))
        object.__setattr__(self, "unpaid", MappingProxyType(unpaid))


def allocate_multi_currency(
    *,
    target: TargetWeights,
    holdings: Mapping[Instrument, int],
    cash: Mapping[Currency, Decimal],
    prices: Mapping[Instrument, Decimal],
    fx: FxQuote,
    cost_models: Mapping[Currency, CostModel],
    skip_threshold: Decimal = _DEFAULT_SKIP_THRESHOLD,
    kept: Collection[Instrument] = frozenset(),
    allow_fx: bool = True,
    min_fx_krw: Decimal = _ZERO,
) -> MultiCurrencyAllocation:
    """원화·달러 목표 비중을 주식 수, 매매 수량, 단일 방향 환전으로 바꾼다.

    @doc: knowledge/semantic/design/Allocation.md#74-allocate_multi_currency
    """
    if not isinstance(target, TargetWeights):
        raise TypeError(f"target must be TargetWeights, got {type(target).__name__}")
    held = _copy_quantities(holdings, "holdings")
    if any(quantity < 0 for quantity in held.values()):
        raise ValueError("holdings must not be negative")
    raw_cash = _copy_cash(cash)
    balances = {Currency.KRW: _ZERO, Currency.USD: _ZERO} | raw_cash
    quotes = _copy_prices(prices)
    if not isinstance(fx, FxQuote):
        raise TypeError(f"fx must be FxQuote, got {type(fx).__name__}")
    models = _copy_cost_models(cost_models)
    if not 0 <= require_decimal(skip_threshold, "skip_threshold") <= 1:
        raise ValueError(f"skip_threshold must be in [0, 1], got {skip_threshold}")
    if not isinstance(allow_fx, bool):
        raise TypeError(f"allow_fx must be bool, got {type(allow_fx).__name__}")
    if require_decimal(min_fx_krw, "min_fx_krw") < 0:
        raise ValueError(f"min_fx_krw must not be negative, got {min_fx_krw}")
    unchanged = _require_kept(kept)
    _require_allocatable_target(target)
    instruments = _instruments_to_allocate(target, held)
    missing_prices = [instrument.symbol for instrument in instruments if instrument not in quotes]
    if missing_prices:
        raise ValueError(f"prices are missing for {', '.join(missing_prices)}")
    needed_currencies = {instrument.currency for instrument in instruments}
    missing_models = [c.value for c in _SUPPORTED_CURRENCIES if c in needed_currencies and c not in models]
    if missing_models:
        raise ValueError(f"cost_models are missing for {', '.join(missing_models)}")

    with localcontext() as context:
        context.prec = _PRECISION
        total_value_krw = _total_value_krw(balances, held, quotes, instruments, fx.krw_per_usd)
        unpaid = {c: -balances[c] for c in _SUPPORTED_CURRENCIES if balances[c] < 0}
        if unpaid:
            return MultiCurrencyAllocation(
                target_shares={i: held[i] for i in instruments if held.get(i, 0) > 0},
                trades={},
                fx_conversions=(),
                costs={Currency.KRW: _ZERO, Currency.USD: _ZERO},
                total_cost_krw=_ZERO,
                cash=balances,
                total_value_krw=total_value_krw,
                unpaid=unpaid,
            )

        deltas: dict[Instrument, int] = {}
        for instrument in instruments:
            holding = held.get(instrument, 0)
            if instrument in unchanged and holding > 0:
                deltas[instrument] = 0
                continue
            weight = target.weights.get(instrument, _ZERO)
            price_krw = _to_krw(quotes[instrument], instrument.currency, fx.krw_per_usd)
            shares = _desired_shares(weight, holding, price_krw, total_value_krw, skip_threshold)
            deltas[instrument] = shares - holding

        available: dict[Currency, Decimal] = {}
        costs: dict[Currency, Decimal] = {}
        sells_by_ccy: dict[Currency, dict[Instrument, int]] = {}
        wanted_by_ccy: dict[Currency, dict[Instrument, int]] = {}
        for currency in _SUPPORTED_CURRENCIES:
            sells = {i: -d for i, d in deltas.items() if i.currency is currency and d < 0}
            wanted = {i: d for i, d in deltas.items() if i.currency is currency and d > 0}
            sells_by_ccy[currency] = sells
            wanted_by_ccy[currency] = wanted
            if sells:
                budget, sell_cost = _sell_currency(
                    sells, quotes, models[currency], balances[currency], currency
                )
            else:
                budget, sell_cost = balances[currency], _ZERO
            available[currency] = budget
            costs[currency] = sell_cost

        conversions: tuple[FxConversion, ...] = ()
        if allow_fx:
            conversion = _plan_fx(available, wanted_by_ccy, quotes, models, fx, min_fx_krw)
            if conversion is not None:
                conversions = (conversion,)
                if conversion.direction is FxDirection.KRW_TO_USD:
                    available[Currency.KRW] -= conversion.from_amount
                    available[Currency.USD] += conversion.to_amount
                else:
                    available[Currency.USD] -= conversion.from_amount
                    available[Currency.KRW] += conversion.to_amount

        buys_all: dict[Instrument, int] = {}
        final_cash = dict(balances)
        for currency in _SUPPORTED_CURRENCIES:
            wanted = wanted_by_ccy[currency]
            if wanted:
                bought, spent, buy_cost = _buy(wanted, quotes, models[currency], available[currency])
                buys_all |= bought
                final_cash[currency] = available[currency] - spent
                costs[currency] += buy_cost
            else:
                final_cash[currency] = available[currency]

        trades = {
            i: -q for currency in _SUPPORTED_CURRENCIES for i, q in sells_by_ccy[currency].items()
        } | buys_all
        final_shares = {i: held.get(i, 0) + trades.get(i, 0) for i in instruments}
        spread_cost_krw = sum((c.spread_cost_krw for c in conversions), _ZERO)
        total_cost_krw = costs[Currency.KRW] + costs[Currency.USD] * fx.krw_per_usd + spread_cost_krw
        return MultiCurrencyAllocation(
            target_shares={i: quantity for i, quantity in final_shares.items() if quantity > 0},
            trades=trades,
            fx_conversions=conversions,
            costs=costs,
            total_cost_krw=total_cost_krw,
            cash=final_cash,
            total_value_krw=total_value_krw,
            unpaid={},
        )


def _copy_currency_amounts(value: object, name: str) -> dict[Currency, Decimal]:
    copied: dict[Currency, Decimal] = {}
    for currency, amount in _require_mapping(value, name).items():
        if not isinstance(currency, Currency):
            raise TypeError(f"{name} keys must be Currency, got {type(currency).__name__}")
        copied[currency] = require_decimal(amount, f"{name} of {currency}")
    return copied


def _copy_cost_models(value: object) -> dict[Currency, CostModel]:
    copied: dict[Currency, CostModel] = {}
    for currency, model in _require_mapping(value, "cost_models").items():
        if not isinstance(currency, Currency):
            raise TypeError(f"cost_models keys must be Currency, got {type(currency).__name__}")
        if not isinstance(model, CostModel):
            raise TypeError(f"cost_models values must be CostModel, got {type(model).__name__}")
        copied[currency] = model
    return copied


def _is_allocatable(instrument: Instrument) -> bool:
    return instrument.currency in _SUPPORTED_CURRENCIES and not instrument.asset_class.is_derivative


def _require_allocatable_target(target: TargetWeights) -> None:
    for instrument, weight in target.weights.items():
        if weight == 0:
            continue
        if instrument.currency not in _SUPPORTED_CURRENCIES:
            raise ValueError(f"{instrument.symbol} currency {instrument.currency} is not supported")
        if instrument.asset_class.is_derivative:
            raise ValueError(f"{instrument.symbol} is a derivative; only shares are supported")
    for currency, weight in target.cash.items():
        if currency not in _SUPPORTED_CURRENCIES and weight > 0:
            raise ValueError(f"cash weight of {currency} must be 0; only KRW and USD are supported")


def _instruments_to_allocate(
    target: TargetWeights, held: Mapping[Instrument, int]
) -> list[Instrument]:
    instruments = [instrument for instrument, weight in target.weights.items() if weight > 0]
    chosen = set(instruments)
    instruments += [
        i for i, quantity in held.items() if quantity > 0 and i not in chosen and _is_allocatable(i)
    ]
    return instruments


def _to_krw(amount: Decimal, currency: Currency, krw_per_usd: Decimal) -> Decimal:
    return amount if currency is Currency.KRW else amount * krw_per_usd


def _total_value_krw(
    balances: Mapping[Currency, Decimal],
    held: Mapping[Instrument, int],
    prices: Mapping[Instrument, Decimal],
    instruments: list[Instrument],
    krw_per_usd: Decimal,
) -> Decimal:
    cash_krw = balances[Currency.KRW] + balances[Currency.USD] * krw_per_usd
    holdings_krw = sum(
        (_to_krw(held.get(i, 0) * prices[i], i.currency, krw_per_usd) for i in instruments),
        _ZERO,
    )
    return cash_krw + holdings_krw


def _sell_currency(
    sells: Mapping[Instrument, int],
    prices: Mapping[Instrument, Decimal],
    cost_model: CostModel,
    cash: Decimal,
    currency: Currency,
) -> tuple[Decimal, Decimal]:
    budget = cash
    total_cost = _ZERO
    for instrument, quantity in sells.items():
        price = prices[instrument]
        cost = cost_model.estimate(
            side=TradeSide.SELL, instrument=instrument, quantity=quantity, price=price
        )
        budget += quantity * price - cost
        total_cost += cost
    if budget < 0:
        raise ValueError(f"sell costs exceed sell proceeds and {currency} cash by {-budget}")
    return budget, total_cost


def _plan_fx(
    available: Mapping[Currency, Decimal],
    wanted_by_ccy: Mapping[Currency, dict[Instrument, int]],
    prices: Mapping[Instrument, Decimal],
    models: Mapping[Currency, CostModel],
    fx: FxQuote,
    min_fx_krw: Decimal,
) -> FxConversion | None:
    needs: dict[Currency, Decimal] = {}
    for currency in _SUPPORTED_CURRENCIES:
        wanted = wanted_by_ccy[currency]
        if not wanted:
            needs[currency] = _ZERO
            continue
        model = models[currency]
        needs[currency] = sum(
            (
                q * prices[i]
                + model.estimate(side=TradeSide.BUY, instrument=i, quantity=q, price=prices[i])
                for i, q in wanted.items()
            ),
            _ZERO,
        )

    short_krw = max(needs[Currency.KRW] - available[Currency.KRW], _ZERO)
    surplus_krw = max(available[Currency.KRW] - needs[Currency.KRW], _ZERO)
    short_usd = max(needs[Currency.USD] - available[Currency.USD], _ZERO)
    surplus_usd = max(available[Currency.USD] - needs[Currency.USD], _ZERO)

    if short_usd > 0 and surplus_krw > 0:
        rate = fx.effective_buy_usd_rate()
        needed_krw = (short_usd * rate).quantize(_CURRENCY_UNITS[Currency.KRW], rounding=ROUND_CEILING)
        cap_krw = min(surplus_krw, needed_krw).quantize(_CURRENCY_UNITS[Currency.KRW], rounding=ROUND_FLOOR)
        if cap_krw <= 0 or cap_krw < min_fx_krw:
            return None
        usd_bought = (cap_krw / rate).quantize(_CURRENCY_UNITS[Currency.USD], rounding=ROUND_FLOOR)
        if usd_bought <= 0:
            return None
        # 버려진 센트 단위에 대해 원화를 더 빼지 않도록 실제 매수 달러에 맞춘 최소 원화만 차감한다.
        krw_paid = min(
            cap_krw,
            (usd_bought * rate).quantize(_CURRENCY_UNITS[Currency.KRW], rounding=ROUND_CEILING),
        )
        if krw_paid <= 0 or krw_paid < min_fx_krw:
            return None
        spread_cost_krw = max(krw_paid - usd_bought * fx.krw_per_usd, _ZERO)
        return FxConversion(
            direction=FxDirection.KRW_TO_USD,
            from_amount=krw_paid,
            to_amount=usd_bought,
            mid_rate=fx.krw_per_usd,
            effective_rate=rate,
            spread_cost_krw=spread_cost_krw,
        )

    if short_krw > 0 and surplus_usd > 0:
        rate = fx.effective_sell_usd_rate()
        needed_usd = (short_krw / rate).quantize(_CURRENCY_UNITS[Currency.USD], rounding=ROUND_CEILING)
        cap_usd = min(surplus_usd, needed_usd).quantize(_CURRENCY_UNITS[Currency.USD], rounding=ROUND_FLOOR)
        if cap_usd <= 0 or cap_usd * fx.krw_per_usd < min_fx_krw:
            return None
        krw_received = (cap_usd * rate).quantize(_CURRENCY_UNITS[Currency.KRW], rounding=ROUND_FLOOR)
        if krw_received <= 0:
            return None
        usd_sold = min(
            cap_usd,
            (krw_received / rate).quantize(_CURRENCY_UNITS[Currency.USD], rounding=ROUND_CEILING),
        )
        if usd_sold <= 0 or usd_sold * fx.krw_per_usd < min_fx_krw:
            return None
        spread_cost_krw = max(usd_sold * fx.krw_per_usd - krw_received, _ZERO)
        return FxConversion(
            direction=FxDirection.USD_TO_KRW,
            from_amount=usd_sold,
            to_amount=krw_received,
            mid_rate=fx.krw_per_usd,
            effective_rate=rate,
            spread_cost_krw=spread_cost_krw,
        )

    return None
