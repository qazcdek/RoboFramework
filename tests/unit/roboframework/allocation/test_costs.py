"""비용 모델: 추상 클래스의 입력·결과 검사, 비용 0 구현, 비율 구현.

@doc: knowledge/semantic/design/Allocation.md#6-테스트
"""

import dataclasses
from decimal import Decimal

import pytest

from roboframework.allocation import CostModel, RateCostModel, TradeSide, ZeroCostModel
from roboframework.market import AssetClass, Instrument, Market

SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)


class _FixedCost(CostModel):
    """돌려줄 값을 정해 둔 가짜 비용 모델. 받은 인자를 기록한다."""

    def __init__(self, result: object) -> None:
        self.result = result
        self.calls: list[dict] = []

    def _estimate(self, **kwargs: object) -> Decimal:
        self.calls.append(kwargs)
        return self.result  # type: ignore[return-value]


def _estimate_with(model: CostModel, **overrides: object) -> Decimal:
    arguments = {
        "side": TradeSide.BUY,
        "instrument": SAMSUNG,
        "quantity": 10,
        "price": Decimal(70000),
    }
    return model.estimate(**(arguments | overrides))


class TestTradeSide:
    """TradeSide: 매매 방향의 값.

    @doc: knowledge/semantic/design/Allocation.md#31-tradeside
    """

    def test_trade_side_values(self) -> None:
        assert TradeSide.BUY == "buy"
        assert TradeSide.SELL == "sell"


class TestCostModel:
    """CostModel: 입력 검사, 구현 호출, 결과 검사.

    @doc: knowledge/semantic/design/Allocation.md#32-costmodel
    """

    def test_cost_model_requires_estimate_implementation(self) -> None:
        with pytest.raises(TypeError):
            CostModel()  # type: ignore[abstract]

    def test_estimate_passes_checked_arguments_and_returns_cost(self) -> None:
        model = _FixedCost(Decimal("12.5"))
        assert _estimate_with(model, side=TradeSide.SELL) == Decimal("12.5")
        assert model.calls == [
            {"side": TradeSide.SELL, "instrument": SAMSUNG, "quantity": 10, "price": Decimal(70000)}
        ]

    @pytest.mark.parametrize(
        "overrides",
        [
            {"side": "buy"},
            {"instrument": "005930"},
            {"quantity": 10.0},
            {"quantity": True},
            {"quantity": Decimal(10)},
            {"price": 70000},
            {"price": 70000.0},
        ],
    )
    def test_estimate_rejects_wrong_input_types(self, overrides: dict) -> None:
        model = _FixedCost(Decimal(0))
        with pytest.raises(TypeError):
            _estimate_with(model, **overrides)
        assert model.calls == []

    @pytest.mark.parametrize(
        "overrides",
        [
            {"quantity": 0},
            {"quantity": -1},
            {"price": Decimal(0)},
            {"price": Decimal(-1)},
            {"price": Decimal("NaN")},
        ],
    )
    def test_estimate_rejects_wrong_input_values(self, overrides: dict) -> None:
        model = _FixedCost(Decimal(0))
        with pytest.raises(ValueError):
            _estimate_with(model, **overrides)
        assert model.calls == []

    @pytest.mark.parametrize("result", [1.5, 1, None])
    def test_estimate_rejects_non_decimal_cost(self, result: object) -> None:
        with pytest.raises(TypeError):
            _estimate_with(_FixedCost(result))

    @pytest.mark.parametrize("result", [Decimal(-1), Decimal("NaN"), Decimal("Infinity")])
    def test_estimate_rejects_negative_or_infinite_cost(self, result: Decimal) -> None:
        with pytest.raises(ValueError):
            _estimate_with(_FixedCost(result))


class TestZeroCostModel:
    """ZeroCostModel: 늘 비용 0.

    @doc: knowledge/semantic/design/Allocation.md#33-zerocostmodel
    """

    @pytest.mark.parametrize("side", list(TradeSide))
    def test_zero_cost_model_is_always_zero(self, side: TradeSide) -> None:
        cost = _estimate_with(ZeroCostModel(), side=side)
        assert cost == 0
        assert isinstance(cost, Decimal)


def _rate_model(**overrides: object) -> RateCostModel:
    rates = {
        "buy_fee_rate": Decimal("0.00015"),
        "sell_fee_rate": Decimal("0.00015"),
        "sell_tax_rate": Decimal("0.0018"),
    }
    return RateCostModel(**(rates | overrides))


class TestRateCostModel:
    """RateCostModel: 매수·매도 비용 값과 비율 검사.

    @doc: knowledge/semantic/design/Allocation.md#34-ratecostmodel
    """

    def test_rate_cost_model_buy_uses_buy_fee_rate(self) -> None:
        assert _estimate_with(_rate_model(), side=TradeSide.BUY) == Decimal("105")

    def test_rate_cost_model_sell_uses_fee_and_tax_rates(self) -> None:
        assert _estimate_with(_rate_model(), side=TradeSide.SELL) == Decimal("1365")

    def test_rate_cost_model_does_not_round_to_won(self) -> None:
        model = _rate_model()
        assert _estimate_with(model, quantity=1, price=Decimal(1001)) == Decimal("0.15015")

    def test_rate_cost_model_has_no_default_rates(self) -> None:
        with pytest.raises(TypeError):
            RateCostModel()  # type: ignore[call-arg]
        with pytest.raises(TypeError):
            RateCostModel(buy_fee_rate=Decimal(0), sell_fee_rate=Decimal(0))  # type: ignore[call-arg]

    @pytest.mark.parametrize("rate", [0.001, 0, None])
    def test_rate_cost_model_rejects_non_decimal_rates(self, rate: object) -> None:
        with pytest.raises(TypeError):
            _rate_model(sell_tax_rate=rate)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"buy_fee_rate": Decimal("-0.001")},
            {"buy_fee_rate": Decimal(1)},
            {"sell_fee_rate": Decimal("1.5")},
            {"sell_tax_rate": Decimal("NaN")},
            {"sell_fee_rate": Decimal("0.5"), "sell_tax_rate": Decimal("0.5")},
        ],
    )
    def test_rate_cost_model_rejects_out_of_range_rates(self, overrides: dict) -> None:
        with pytest.raises(ValueError):
            _rate_model(**overrides)

    def test_rate_cost_model_accepts_zero_rates_and_is_frozen(self) -> None:
        model = _rate_model(buy_fee_rate=Decimal(0), sell_fee_rate=Decimal(0), sell_tax_rate=Decimal(0))
        assert _estimate_with(model, side=TradeSide.SELL) == 0
        with pytest.raises(dataclasses.FrozenInstanceError):
            model.buy_fee_rate = Decimal(1)  # type: ignore[misc]


class TestOnDay:
    """CostModel.on: 날짜와 관계없는 모델은 자기 자신.

    @doc: knowledge/semantic/design/Allocation.md#32-costmodel
    """

    def test_on_returns_the_same_model(self) -> None:
        from datetime import date

        rate = RateCostModel(buy_fee_rate=Decimal(0), sell_fee_rate=Decimal(0), sell_tax_rate=Decimal(0))
        zero = ZeroCostModel()
        assert rate.on(date(2026, 1, 2)) is rate
        assert zero.on(date(2026, 1, 2)) is zero
