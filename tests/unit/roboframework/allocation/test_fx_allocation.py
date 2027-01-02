"""원화·달러 다중 통화 배분과 단일 방향 환전 시험.

@doc: knowledge/semantic/design/Allocation.md#6-테스트
"""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from roboframework.allocation import (
    FxConversion,
    FxDirection,
    FxQuote,
    MultiCurrencyAllocation,
    RateCostModel,
    ZeroCostModel,
    allocate,
    allocate_multi_currency,
)
from roboframework.market import AssetClass, Currency, Instrument, Market, OptionRight
from roboframework.models import TargetWeights

AS_OF = datetime(2027, 1, 1, 0, 0, tzinfo=UTC)
KR_STOCK = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
US_STOCK = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
US_ETF = Instrument(market=Market.US, symbol="SPY", asset_class=AssetClass.ETF)
KR_OPTION = Instrument(
    market=Market.KR,
    symbol="201W1340",
    asset_class=AssetClass.OPTION,
    underlying="KOSPI200",
    expiry=date(2027, 1, 14),
    strike=Decimal(340),
    right=OptionRight.CALL,
)
FX_ZERO = FxQuote(krw_per_usd=Decimal(1400), as_of=AS_OF, source="test")
FX_SPREAD = FxQuote(
    krw_per_usd=Decimal(1400),
    as_of=AS_OF,
    source="test",
    buy_usd_spread_rate=Decimal("0.002"),
    sell_usd_spread_rate=Decimal("0.002"),
)
ZERO = ZeroCostModel()
US_FEE = RateCostModel(
    buy_fee_rate=Decimal("0.0025"),
    sell_fee_rate=Decimal("0.0025"),
    sell_tax_rate=Decimal(0),
)
KR_FEE = RateCostModel(
    buy_fee_rate=Decimal("0.00015"),
    sell_fee_rate=Decimal("0.00015"),
    sell_tax_rate=Decimal("0.0020"),
)


def _target(weights: dict[Instrument, Decimal], *, krw: Decimal = Decimal(0), usd: Decimal = Decimal(0)) -> TargetWeights:
    return TargetWeights(as_of=AS_OF, weights=weights, cash={Currency.KRW: krw, Currency.USD: usd})


class TestFxTypes:
    """FxQuote·FxConversion·MultiCurrencyAllocation 값 검증.

    @doc: knowledge/semantic/design/Allocation.md#71-fxquote
    """

    def test_fx_quote_validates_fields_and_computes_effective_rates(self) -> None:
        assert FX_SPREAD.effective_buy_usd_rate() == Decimal("1402.8")
        assert FX_SPREAD.effective_sell_usd_rate() == Decimal("1397.2")
        with pytest.raises(ValueError, match="krw_per_usd"):
            FxQuote(krw_per_usd=Decimal(0), as_of=AS_OF, source="test")
        with pytest.raises(ValueError, match="time zone"):
            FxQuote(krw_per_usd=Decimal(1400), as_of=datetime(2027, 1, 1), source="test")
        with pytest.raises(ValueError, match="non-empty"):
            FxQuote(krw_per_usd=Decimal(1400), as_of=AS_OF, source=" ")
        with pytest.raises(ValueError, match="buy_usd_spread_rate"):
            FxQuote(
                krw_per_usd=Decimal(1400),
                as_of=AS_OF,
                source="test",
                buy_usd_spread_rate=Decimal(1),
            )

    def test_fx_conversion_checks_direction_against_rate(self) -> None:
        with pytest.raises(ValueError, match="KRW_TO_USD"):
            FxConversion(
                direction=FxDirection.KRW_TO_USD,
                from_amount=Decimal(1400),
                to_amount=Decimal(1),
                mid_rate=Decimal(1400),
                effective_rate=Decimal(1399),
                spread_cost_krw=Decimal(0),
            )
        with pytest.raises(ValueError, match="USD_TO_KRW"):
            FxConversion(
                direction=FxDirection.USD_TO_KRW,
                from_amount=Decimal(1),
                to_amount=Decimal(1400),
                mid_rate=Decimal(1400),
                effective_rate=Decimal(1401),
                spread_cost_krw=Decimal(0),
            )

    def test_result_rejects_trades_when_unpaid_and_freezes_mappings(self) -> None:
        with pytest.raises(ValueError, match="unpaid"):
            MultiCurrencyAllocation(
                target_shares={},
                trades={US_STOCK: 1},
                fx_conversions=(),
                costs={Currency.KRW: Decimal(0), Currency.USD: Decimal(0)},
                total_cost_krw=Decimal(0),
                cash={Currency.KRW: Decimal(0), Currency.USD: Decimal(-1)},
                total_value_krw=Decimal(-1400),
                unpaid={Currency.USD: Decimal(1)},
            )
        result = allocate_multi_currency(
            target=_target({US_STOCK: Decimal("0.5")}, usd=Decimal("0.5")),
            holdings={},
            cash={Currency.KRW: Decimal(0), Currency.USD: Decimal(1000)},
            prices={US_STOCK: Decimal(200)},
            fx=FX_ZERO,
            cost_models={Currency.USD: ZERO},
        )
        with pytest.raises(TypeError):
            result.trades[KR_STOCK] = 1  # type: ignore[index]


class TestMultiCurrencyAllocation:
    """혼합 배분, 단일 방향 환전, 비용·반올림·안전 규칙.

    @doc: knowledge/semantic/design/Allocation.md#74-allocate_multi_currency
    """

    def test_krw_to_usd_conversion_funds_us_buy_with_spread(self) -> None:
        # 총 1,400,000원 = 1,000달러 기준. 50% AAPL($200) -> 2주($400) + 수수료 $1 = $401 필요.
        result = allocate_multi_currency(
            target=_target({KR_STOCK: Decimal("0.4"), US_STOCK: Decimal("0.5")}, krw=Decimal("0.1")),
            holdings={},
            cash={Currency.KRW: Decimal(1_400_000), Currency.USD: Decimal(0)},
            prices={KR_STOCK: Decimal(50_000), US_STOCK: Decimal(200)},
            fx=FX_SPREAD,
            cost_models={Currency.KRW: KR_FEE, Currency.USD: US_FEE},
        )
        assert result.total_value_krw == Decimal(1_400_000)
        assert len(result.fx_conversions) == 1
        conv = result.fx_conversions[0]
        assert conv.direction is FxDirection.KRW_TO_USD
        assert conv.from_amount == Decimal(562_523)  # ceil(401 * 1402.8)
        assert conv.to_amount == Decimal("401.00")
        assert conv.spread_cost_krw == Decimal("1123")
        assert result.trades[KR_STOCK] == 11
        assert result.trades[US_STOCK] == 2
        assert result.cash[Currency.KRW] >= 0
        assert result.cash[Currency.USD] == Decimal("0.00")
        assert result.costs[Currency.USD] == Decimal("1.0000")
        assert result.total_cost_krw == (
            result.costs[Currency.KRW] + result.costs[Currency.USD] * FX_SPREAD.krw_per_usd + conv.spread_cost_krw
        )
        assert result.unpaid == {}

    def test_usd_to_krw_conversion_after_selling_us_stock(self) -> None:
        # AAPL 5주($1,000 = 1,400,000원) 전량 매도 후 KRW 주식을 100% 매수.
        result = allocate_multi_currency(
            target=_target({KR_STOCK: Decimal(1)}),
            holdings={US_STOCK: 5},
            cash={Currency.KRW: Decimal(0), Currency.USD: Decimal(0)},
            prices={KR_STOCK: Decimal(100_000), US_STOCK: Decimal(200)},
            fx=FX_SPREAD,
            cost_models={Currency.KRW: ZERO, Currency.USD: ZERO},
        )
        assert result.trades[US_STOCK] == -5
        assert len(result.fx_conversions) == 1
        conv = result.fx_conversions[0]
        assert conv.direction is FxDirection.USD_TO_KRW
        assert conv.to_amount == Decimal(1_397_200)
        assert conv.from_amount == Decimal("1000.00")
        assert conv.spread_cost_krw == Decimal(2800)
        assert result.trades[KR_STOCK] == 13
        assert result.cash[Currency.KRW] == Decimal(97_200)
        assert result.cash[Currency.USD] == Decimal("0.00")

    def test_allow_fx_false_keeps_each_currency_within_own_cash(self) -> None:
        result = allocate_multi_currency(
            target=_target({KR_STOCK: Decimal("0.5"), US_STOCK: Decimal("0.5")}),
            holdings={},
            cash={Currency.KRW: Decimal(1_400_000), Currency.USD: Decimal(0)},
            prices={KR_STOCK: Decimal(100_000), US_STOCK: Decimal(200)},
            fx=FX_ZERO,
            cost_models={Currency.KRW: ZERO, Currency.USD: ZERO},
            allow_fx=False,
        )
        assert result.fx_conversions == ()
        assert result.trades == {KR_STOCK: 7}
        assert result.cash[Currency.USD] == Decimal(0)
        assert result.cash[Currency.KRW] == Decimal(700_000)

    def test_min_fx_krw_skips_tiny_conversion(self) -> None:
        # AAPL 1주($10 = 14,000원)만 부족하고 min_fx_krw가 50,000원이면 환전을 건너뛴다.
        result = allocate_multi_currency(
            target=_target({US_STOCK: Decimal("0.05")}, krw=Decimal("0.95")),
            holdings={},
            cash={Currency.KRW: Decimal(1_000_000), Currency.USD: Decimal(20)},
            prices={US_STOCK: Decimal(10)},
            fx=FX_ZERO,
            cost_models={Currency.USD: ZERO},
            min_fx_krw=Decimal(50_000),
        )
        assert result.fx_conversions == ()
        assert result.trades == {US_STOCK: 2}
        assert result.cash[Currency.USD] == Decimal(0)

    def test_negative_usd_or_krw_cash_halts_all_trades_and_fx(self) -> None:
        result = allocate_multi_currency(
            target=_target({KR_STOCK: Decimal("0.5"), US_STOCK: Decimal("0.5")}),
            holdings={KR_STOCK: 1, US_STOCK: 2},
            cash={Currency.KRW: Decimal(1_000_000), Currency.USD: Decimal("-10.50")},
            prices={KR_STOCK: Decimal(50_000), US_STOCK: Decimal(200)},
            fx=FX_ZERO,
            cost_models={Currency.KRW: ZERO, Currency.USD: ZERO},
        )
        assert result.trades == {}
        assert result.fx_conversions == ()
        assert result.total_cost_krw == Decimal(0)
        assert result.target_shares == {KR_STOCK: 1, US_STOCK: 2}
        assert result.unpaid == {Currency.USD: Decimal("10.50")}

    def test_derivatives_kept_in_holdings_and_rejected_in_target(self) -> None:
        result = allocate_multi_currency(
            target=_target({US_ETF: Decimal("0.5")}, usd=Decimal("0.5")),
            holdings={KR_OPTION: 3},
            cash={Currency.KRW: Decimal(0), Currency.USD: Decimal(1000)},
            prices={US_ETF: Decimal(250)},
            fx=FX_ZERO,
            cost_models={Currency.USD: ZERO},
        )
        assert result.trades == {US_ETF: 2}
        assert KR_OPTION not in result.target_shares
        with pytest.raises(ValueError, match="derivative"):
            allocate_multi_currency(
                target=_target({KR_OPTION: Decimal("0.5")}, krw=Decimal("0.5")),
                holdings={},
                cash={Currency.KRW: Decimal(1_000_000), Currency.USD: Decimal(0)},
                prices={KR_OPTION: Decimal(1000)},
                fx=FX_ZERO,
                cost_models={Currency.KRW: ZERO},
            )

    def test_missing_cost_model_for_active_currency_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="USD"):
            allocate_multi_currency(
                target=_target({US_STOCK: Decimal("0.5")}, usd=Decimal("0.5")),
                holdings={},
                cash={Currency.USD: Decimal(1000)},
                prices={US_STOCK: Decimal(100)},
                fx=FX_ZERO,
                cost_models={Currency.KRW: ZERO},
            )

    def test_kept_and_skip_threshold_prevent_unnecessary_us_trades(self) -> None:
        # AAPL 5주($1,000 = 1,400,000원), 총 2,800,000원. 목표 50.2%는 차이 0.2%p < 0.5%p라 건너뜀.
        result = allocate_multi_currency(
            target=_target({US_STOCK: Decimal("0.502"), US_ETF: Decimal("0.498")}),
            holdings={US_STOCK: 5, US_ETF: 5},
            cash={Currency.KRW: Decimal(0), Currency.USD: Decimal(0)},
            prices={US_STOCK: Decimal(200), US_ETF: Decimal(200)},
            fx=FX_ZERO,
            cost_models={Currency.USD: ZERO},
            kept={US_ETF},
        )
        assert result.trades == {}
        assert result.fx_conversions == ()

    def test_legacy_krw_allocate_keeps_usd_cash_untouched(self) -> None:
        result = allocate(
            target=TargetWeights(as_of=AS_OF, weights={KR_STOCK: Decimal("0.5")}, cash={Currency.KRW: Decimal("0.5")}),
            holdings={US_STOCK: 2},
            cash={Currency.KRW: Decimal(1_000_000), Currency.USD: Decimal(5000)},
            prices={KR_STOCK: Decimal(50_000)},
            cost_model=ZERO,
        )
        assert result.trades == {KR_STOCK: 10}
        assert result.cash == {Currency.KRW: Decimal(500_000), Currency.USD: Decimal(5000)}
        assert US_STOCK not in result.target_shares
