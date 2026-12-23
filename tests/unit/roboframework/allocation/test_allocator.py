"""자금 배분: 주식 수 내림, 비용과 현금, 건너뛰기, 전량 매도, 국내 제한, 입력 검사, 결과 값.

@doc: knowledge/semantic/design/Allocation.md#6-테스트
"""

import dataclasses
import subprocess
import sys
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from roboframework.allocation import (
    Allocation,
    CostModel,
    RateCostModel,
    TradeSide,
    ZeroCostModel,
    allocate,
)
from roboframework.market import AssetClass, Currency, Instrument, Market, OptionRight
from roboframework.models import TargetWeights

AS_OF = datetime(2026, 12, 1, tzinfo=UTC)
A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.ETF)
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
CALL = Instrument(
    market=Market.KR,
    symbol="201W1340",
    asset_class=AssetClass.OPTION,
    underlying="KOSPI200",
    expiry=date(2026, 12, 10),
    strike=Decimal(340),
    right=OptionRight.CALL,
)
KIS_LIKE = RateCostModel(
    buy_fee_rate=Decimal("0.00015"),
    sell_fee_rate=Decimal("0.00015"),
    sell_tax_rate=Decimal("0.0018"),
)


def _target_of(weights: dict, **other_cash: Decimal) -> TargetWeights:
    """종목 비중과 다른 통화 현금 비중을 받고 나머지를 원화 현금 비중으로 채운다."""
    extra = {Currency(code): weight for code, weight in other_cash.items()}
    rest = 1 - sum(weights.values(), Decimal(0)) - sum(extra.values(), Decimal(0))
    return TargetWeights(as_of=AS_OF, weights=weights, cash={Currency.KRW: rest} | extra)


def _run(target: TargetWeights, **overrides: object) -> Allocation:
    arguments = {
        "target": target,
        "holdings": {},
        "cash": {Currency.KRW: Decimal(1_000_000)},
        "prices": {A: Decimal(1000), B: Decimal(1000)},
        "cost_model": ZeroCostModel(),
    }
    return allocate(**(arguments | overrides))


class _FixedCost(CostModel):
    """방향별로 정해 둔 함수로 비용을 내는 가짜 비용 모델."""

    def __init__(self, buy=lambda q: Decimal(0), sell=lambda q: Decimal(0)) -> None:
        self.buy = buy
        self.sell = sell

    def _estimate(self, *, side, instrument, quantity, price) -> Decimal:
        return (self.buy if side is TradeSide.BUY else self.sell)(quantity)


class TestRounding:
    """주식 수 내림과 남는 돈의 현금화.

    @doc: knowledge/semantic/design/Allocation.md#43-계산-순서
    """

    def test_shares_are_rounded_down_and_rest_stays_cash(self) -> None:
        result = _run(
            _target_of({A: Decimal("0.5"), B: Decimal("0.3")}),
            prices={A: Decimal(30000), B: Decimal(7000)},
        )
        assert result.trades == {A: 16, B: 42}
        assert result.target_shares == {A: 16, B: 42}
        assert result.cash == {Currency.KRW: Decimal(226_000)}
        assert result.total_cost == 0

    def test_missing_krw_cash_counts_as_zero(self) -> None:
        result = _run(_target_of({A: Decimal(1)}), cash={})
        assert result.trades == {}
        assert result.target_shares == {}
        assert result.cash == {Currency.KRW: Decimal(0)}


class TestCashAfterCosts:
    """비용을 뗀 뒤 매매 뒤 현금이 음수가 되지 않음과 비용 모델의 값.

    @doc: knowledge/semantic/design/Allocation.md#43-계산-순서
    """

    def test_buy_is_reduced_so_cost_fits_in_cash(self) -> None:
        model = RateCostModel(
            buy_fee_rate=Decimal("0.001"), sell_fee_rate=Decimal(0), sell_tax_rate=Decimal(0)
        )
        result = _run(_target_of({A: Decimal(1)}), prices={A: Decimal(10000)}, cost_model=model)
        assert result.trades == {A: 99}
        assert result.total_cost == Decimal(990)
        assert result.cash[Currency.KRW] == Decimal(9010)

    def test_expensive_share_with_tight_budget_is_not_bought(self) -> None:
        result = _run(
            _target_of({A: Decimal(1)}),
            cash={Currency.KRW: Decimal(100_000)},
            prices={A: Decimal(100_000)},
            cost_model=KIS_LIKE,
        )
        assert result.trades == {}
        assert result.target_shares == {}
        assert result.total_cost == 0
        assert result.cash[Currency.KRW] == Decimal(100_000)

    def test_several_buys_are_reduced_by_the_same_ratio(self) -> None:
        model = RateCostModel(
            buy_fee_rate=Decimal("0.01"), sell_fee_rate=Decimal(0), sell_tax_rate=Decimal(0)
        )
        result = _run(
            _target_of({A: Decimal("0.5"), B: Decimal("0.5")}),
            prices={A: Decimal(10000), B: Decimal(10000)},
            cost_model=model,
        )
        assert result.trades == {A: 49, B: 49}
        assert result.total_cost == Decimal(9800)
        assert result.cash[Currency.KRW] == Decimal(10_200)

    def test_buy_is_reduced_when_skipped_holding_uses_cash(self) -> None:
        result = _run(
            _target_of({A: Decimal("0.5"), B: Decimal("0.5")}),
            holdings={A: 504},
            cash={Currency.KRW: Decimal(496_000)},
        )
        assert result.trades == {B: 496}
        assert result.target_shares == {A: 504, B: 496}
        assert result.cash[Currency.KRW] == 0

    def test_cash_stays_non_negative_with_non_monotonic_cost(self) -> None:
        model = _FixedCost(buy=lambda q: Decimal(3000) if q % 2 else Decimal(1))
        result = _run(
            _target_of({A: Decimal(1)}), cash={Currency.KRW: Decimal(10_000)}, cost_model=model
        )
        assert result.trades == {A: 8}
        assert result.cash[Currency.KRW] == Decimal(1999)

    def test_sell_cost_beyond_proceeds_and_cash_is_rejected(self) -> None:
        model = _FixedCost(sell=lambda q: Decimal(20_000))
        with pytest.raises(ValueError, match="sell costs"):
            _run(_target_of({}), holdings={A: 10}, cash={}, cost_model=model)

    def test_rate_cost_model_values_flow_into_sells_buys_and_cash(self) -> None:
        result = _run(
            _target_of({B: Decimal(1)}),
            holdings={A: 100},
            cash={},
            prices={A: Decimal(1000), B: Decimal(500)},
            cost_model=KIS_LIKE,
        )
        assert result.trades == {A: -100, B: 199}
        assert result.target_shares == {B: 199}
        assert result.total_cost == Decimal("209.925")
        assert result.cash[Currency.KRW] == Decimal("290.075")


class TestSkipThreshold:
    """0.5%p 미만 차이의 건너뜀과 기준값 경계.

    @doc: knowledge/semantic/design/Allocation.md#43-계산-순서
    """

    @pytest.mark.parametrize("weight", ["0.104", "0.0951", "0.1"])
    def test_small_weight_difference_is_skipped(self, weight: str) -> None:
        result = _run(_target_of({A: Decimal(weight)}), holdings={A: 100}, cash={Currency.KRW: Decimal(900_000)})
        assert result.trades == {}
        assert result.target_shares == {A: 100}
        assert result.cash[Currency.KRW] == Decimal(900_000)

    @pytest.mark.parametrize(("weight", "trade"), [("0.105", 5), ("0.095", -5)])
    def test_difference_equal_to_threshold_is_traded(self, weight: str, trade: int) -> None:
        result = _run(_target_of({A: Decimal(weight)}), holdings={A: 100}, cash={Currency.KRW: Decimal(900_000)})
        assert result.trades == {A: trade}
        assert result.target_shares == {A: 100 + trade}

    def test_skip_threshold_is_an_argument(self) -> None:
        target = _target_of({A: Decimal("0.105")})
        common = {"holdings": {A: 100}, "cash": {Currency.KRW: Decimal(900_000)}}
        assert _run(target, skip_threshold=Decimal("0.01"), **common).trades == {}
        assert _run(target, skip_threshold=Decimal(0), **common).trades == {A: 5}


class TestFullSell:
    """목표 비중 0인 보유 종목의 전량 매도.

    @doc: knowledge/semantic/design/Allocation.md#43-계산-순서
    """

    @pytest.mark.parametrize("weights", [{}, {A: Decimal(0)}])
    def test_held_instrument_with_zero_weight_is_sold_entirely(self, weights: dict) -> None:
        result = _run(
            _target_of(weights),
            holdings={A: 1},
            cash={Currency.KRW: Decimal(999_000)},
            cost_model=KIS_LIKE,
        )
        assert result.trades == {A: -1}
        assert result.target_shares == {}
        assert result.total_cost == Decimal("1.95")
        assert result.cash[Currency.KRW] == Decimal("999998.05")

    def test_zero_holding_with_zero_weight_needs_no_price(self) -> None:
        result = _run(_target_of({A: Decimal(0)}), holdings={A: 0}, prices={})
        assert result.trades == {}
        assert result.target_shares == {}


class TestKept:
    """포트폴리오 전략이 그대로 두기로 한 종목의 주식 수를 둔다.

    @doc: knowledge/semantic/design/Allocation.md#43-계산-순서
    """

    def test_kept_holding_is_not_rebalanced_after_the_open_jumps(self) -> None:
        # 종가로 5%이던 종목이 시가에 12% 뛰면 비중이 5.6%쯤 되어 0.5%p를 넘는다.
        target = _target_of({A: Decimal("0.05"), B: Decimal("0.5")})
        arguments = {
            "holdings": {A: 50},
            "cash": {Currency.KRW: Decimal(944_000)},
            "prices": {A: Decimal(1120), B: Decimal(1000)},
        }
        assert _run(target, **arguments).trades[A] < 0
        result = _run(target, kept={A}, **arguments)
        assert A not in result.trades
        assert result.target_shares[A] == 50
        assert result.trades[B] > 0

    def test_kept_holding_is_not_sold_even_with_zero_weight(self) -> None:
        result = _run(_target_of({}), holdings={A: 3}, kept=[A], cost_model=KIS_LIKE)
        assert result.trades == {}
        assert result.target_shares == {A: 3}
        assert result.total_cost == 0

    def test_kept_without_holding_changes_nothing(self) -> None:
        target = _target_of({A: Decimal("0.5")})
        assert _run(target, kept=frozenset({A, B})) == _run(target)


class TestDomesticOnly:
    """원화 주식만 배분: 달러 종목·달러 현금·옵션 비중 거부, 그 밖의 보유는 그대로 둠.

    @doc: knowledge/semantic/design/Allocation.md#42-allocate
    """

    def test_dollar_instrument_weight_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="KRW"):
            _run(_target_of({APPLE: Decimal("0.1")}), prices={APPLE: Decimal(200)})

    def test_dollar_and_option_holdings_are_left_untouched(self) -> None:
        result = _run(
            _target_of({A: Decimal("0.5")}),
            holdings={APPLE: 10, CALL: 3},
            cash={Currency.KRW: Decimal(100_000), Currency.USD: Decimal(-5)},
            prices={A: Decimal(1000)},
        )
        # 평가 금액은 원화 현금 100,000원뿐이라 A는 50주를 산다.
        assert result.trades == {A: 50}
        assert result.target_shares == {A: 50}
        assert result.cash == {Currency.KRW: Decimal(50_000), Currency.USD: Decimal(-5)}
        assert result.unpaid == 0

    def test_zero_weight_dollar_and_option_holdings_are_not_sold(self) -> None:
        result = _run(
            _target_of({APPLE: Decimal(0), CALL: Decimal(0)}),
            holdings={APPLE: 10, CALL: 3},
            prices={APPLE: Decimal(200), CALL: Decimal(5)},
        )
        assert result.trades == {}
        assert result.target_shares == {}

    def test_dollar_cash_weight_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="USD"):
            _run(_target_of({}, USD=Decimal("0.1")))

    def test_derivative_weight_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="derivative"):
            _run(_target_of({CALL: Decimal("0.1")}), prices={CALL: Decimal(5)})

    def test_zero_dollar_weight_is_accepted_and_dollar_cash_passes_through(self) -> None:
        result = _run(
            _target_of({APPLE: Decimal(0)}, USD=Decimal(0)),
            cash={Currency.KRW: Decimal(1000), Currency.USD: Decimal("12.34")},
        )
        assert result.cash == {Currency.KRW: Decimal(1000), Currency.USD: Decimal("12.34")}


class TestInvalidInput:
    """가격 누락, 0 이하 가격, 음수 보유 같은 잘못된 입력.

    @doc: knowledge/semantic/design/Allocation.md#42-allocate
    """

    @pytest.mark.parametrize(
        "overrides",
        [
            {"target": {A: Decimal(1)}},
            {"holdings": [(A, 1)]},
            {"holdings": {"000001": 1}},
            {"holdings": {A: 1.0}},
            {"holdings": {A: True}},
            {"cash": {"KRW": Decimal(1)}},
            {"cash": {Currency.KRW: 1000}},
            {"prices": {"000001": Decimal(1000)}},
            {"prices": {A: 1000.0}},
            {"cost_model": None},
            {"skip_threshold": 0.005},
            {"kept": A},
            {"kept": "000001"},
            {"kept": ["000001"]},
        ],
    )
    def test_wrong_input_types_are_rejected(self, overrides: dict) -> None:
        with pytest.raises(TypeError):
            _run(_target_of({A: Decimal("0.5")}), **overrides)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"holdings": {A: -1}},
            {"cash": {Currency.KRW: Decimal("NaN")}},
            {"cash": {Currency.USD: Decimal("-Infinity")}},
            {"prices": {A: Decimal(0)}},
            {"prices": {A: Decimal(-1000)}},
            {"prices": {A: Decimal("NaN")}},
            {"prices": {A: Decimal(1000), B: Decimal(0)}},
            {"skip_threshold": Decimal("-0.001")},
            {"skip_threshold": Decimal("1.001")},
        ],
    )
    def test_wrong_input_values_are_rejected(self, overrides: dict) -> None:
        with pytest.raises(ValueError):
            _run(_target_of({A: Decimal("0.5")}), **overrides)

    def test_missing_price_of_target_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="000002"):
            _run(_target_of({A: Decimal("0.5"), B: Decimal("0.1")}), prices={A: Decimal(1000)})

    def test_missing_price_of_holding_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="000002"):
            _run(_target_of({A: Decimal("0.5")}), holdings={B: 3}, prices={A: Decimal(1000)})


def _allocation(**overrides: object) -> Allocation:
    fields = {
        "target_shares": {A: 3},
        "trades": {A: 3},
        "total_cost": Decimal(0),
        "cash": {Currency.KRW: Decimal(10)},
        "unpaid": Decimal(0),
    }
    return Allocation(**(fields | overrides))


class TestAllocation:
    """Allocation: 결과 값의 검사와 읽기 전용 복사.

    @doc: knowledge/semantic/design/Allocation.md#41-allocation
    """

    def test_allocation_copies_into_read_only_mappings(self) -> None:
        shares = {A: 3}
        result = _allocation(target_shares=shares)
        shares[A] = 4
        assert result.target_shares == {A: 3}
        with pytest.raises(TypeError):
            result.trades[A] = 1  # type: ignore[index]
        with pytest.raises(dataclasses.FrozenInstanceError):
            result.total_cost = Decimal(1)  # type: ignore[misc]

    @pytest.mark.parametrize(
        "overrides",
        [
            {"target_shares": [(A, 3)]},
            {"target_shares": {A: 3.0}},
            {"trades": {"000001": 3}},
            {"total_cost": 0},
            {"cash": {Currency.KRW: 10}},
            {"unpaid": 0},
            {"cash": {"KRW": Decimal(10)}},
        ],
    )
    def test_allocation_rejects_wrong_types(self, overrides: dict) -> None:
        with pytest.raises(TypeError):
            _allocation(**overrides)

    @pytest.mark.parametrize(
        "overrides",
        [
            {"target_shares": {A: 0}},
            {"trades": {A: 0}},
            {"total_cost": Decimal(-1)},
            {"cash": {Currency.KRW: Decimal(-1)}},
            {"cash": {Currency.KRW: Decimal(1)}, "unpaid": Decimal(1)},
            {"cash": {Currency.USD: Decimal(1)}},
            {"cash": {Currency.KRW: Decimal("NaN")}},
            {"cash": {Currency.KRW: Decimal(-1)}, "unpaid": Decimal(1)},
            {"cash": {Currency.KRW: Decimal(-1)}, "unpaid": Decimal(1), "trades": {}, "total_cost": Decimal(1)},
        ],
    )
    def test_allocation_rejects_wrong_values(self, overrides: dict) -> None:
        with pytest.raises(ValueError):
            _allocation(**overrides)


    def test_allocation_accepts_unpaid_without_trades(self) -> None:
        result = _allocation(
            trades={},
            cash={Currency.KRW: Decimal(-7), Currency.USD: Decimal(-1)},
            unpaid=Decimal(7),
        )
        assert result.unpaid == Decimal(7)


class TestUnpaid:
    """원화 현금이 음수(미수금)이면 매매하지 않고 미수 금액을 담는다.

    @doc: knowledge/semantic/design/Allocation.md#43-계산-순서
    """

    def test_negative_krw_cash_holds_everything_and_reports_unpaid(self) -> None:
        cash = {Currency.KRW: Decimal("-1234.5"), Currency.USD: Decimal(3)}
        result = _run(
            _target_of({B: Decimal("0.9")}),
            holdings={A: 100, APPLE: 2},
            cash=cash,
            cost_model=KIS_LIKE,
        )
        assert result.trades == {}
        assert result.target_shares == {A: 100}
        assert result.total_cost == 0
        assert result.cash == cash
        assert result.unpaid == Decimal("1234.5")

    def test_unpaid_is_zero_when_krw_cash_is_not_negative(self) -> None:
        assert _run(_target_of({A: Decimal("0.5")})).unpaid == 0

    def test_input_is_still_checked_while_unpaid(self) -> None:
        with pytest.raises(ValueError, match="000002"):
            _run(_target_of({B: Decimal("0.5")}), cash={Currency.KRW: Decimal(-1)}, prices={})
        with pytest.raises(ValueError, match="KRW"):
            _run(
                _target_of({APPLE: Decimal("0.5")}),
                cash={Currency.KRW: Decimal(-1)},
                prices={APPLE: Decimal(200)},
            )
        with pytest.raises(ValueError):
            _run(_target_of({}), holdings={A: -1}, cash={Currency.KRW: Decimal(-1)})


class TestImportBoundary:
    """자금 배분은 증권사·LLM 패키지를 가져오지 않는다.

    @doc: knowledge/semantic/design/Allocation.md#1-원칙
    """

    def test_allocation_does_not_import_broker_or_llm(self) -> None:
        code = (
            "import sys, roboframework.allocation; "
            "assert 'roboframework.broker' not in sys.modules; "
            "assert 'roboframework.llm' not in sys.modules"
        )
        subprocess.run([sys.executable, "-c", code], check=True)


class _SameRates(RateCostModel):
    """RateCostModel과 같은 비용을 내는 하위 클래스. 타입이 달라 Python 경로로 돈다."""


def _random_case(generator: object) -> dict:
    stocks = [
        Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        for number in range(generator.randint(1, 12))
    ]
    chosen = generator.sample(stocks, generator.randint(0, len(stocks)))
    raw = {item: generator.random() for item in chosen}
    total = sum(raw.values()) * generator.uniform(1.0, 1.3) or 1
    weights = {
        item: Decimal(repr(value / total)).quantize(Decimal("1e-6"), rounding="ROUND_FLOOR")
        for item, value in raw.items()
    }
    holdings = {item: generator.randint(0, 3000) for item in stocks if generator.random() < 0.6}
    return {
        "target": _target_of(weights),
        "holdings": holdings,
        "cash": {Currency.KRW: Decimal(generator.randint(0, 5_000_000)) / 7},
        "prices": {item: Decimal(generator.randint(100, 900_000)) for item in stocks},
        "skip_threshold": Decimal(generator.choice(["0", "0.005", "0.02"])),
        "kept": frozenset(item for item in stocks if generator.random() < 0.2),
    }


def _shape(found: Allocation) -> tuple:
    return (
        list(found.trades.items()),
        dict(found.target_shares),
        found.total_cost.as_tuple(),
        {currency: amount.as_tuple() for currency, amount in found.cash.items()},
        found.unpaid.as_tuple(),
    )


class TestNativePath:
    """Rust 경로와 Python 경로가 같은 결과를 내고, 조건이 맞을 때만 Rust 경로를 쓴다.

    @doc: knowledge/semantic/design/Allocation.md#44-rust로-세는-경로
    """

    @pytest.mark.parametrize("implementation", ["native", "fallback"])
    def test_paths_agree_to_the_digit(self, implementation: str, monkeypatch: pytest.MonkeyPatch) -> None:
        import random

        from roboframework import _native_fallback
        from roboframework.allocation import allocator

        if implementation == "fallback":
            monkeypatch.setattr(allocator, "allocate_shares", _native_fallback.allocate_shares)
        generator = random.Random(11)
        same = _SameRates(
            buy_fee_rate=KIS_LIKE.buy_fee_rate,
            sell_fee_rate=KIS_LIKE.sell_fee_rate,
            sell_tax_rate=KIS_LIKE.sell_tax_rate,
        )
        for _ in range(300):
            case = _random_case(generator)
            for fast, slow in ((KIS_LIKE, same), (ZeroCostModel(), _ZeroAgain())):
                assert _shape(allocate(cost_model=fast, **case)) == _shape(allocate(cost_model=slow, **case))

    def test_the_path_is_chosen_by_cost_model_rounding_and_cash(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from decimal import ROUND_FLOOR, localcontext

        from roboframework.allocation import allocator

        calls = []
        real = allocator.allocate_shares
        monkeypatch.setattr(allocator, "allocate_shares", lambda *args: calls.append(args) or real(*args))
        target = _target_of({A: Decimal("0.5")})
        _run(target, cost_model=KIS_LIKE)
        _run(target)
        assert len(calls) == 2 and calls[0][-1] == (Decimal("0.00015"), Decimal("0.00015"), Decimal("0.0018"))
        assert calls[1][-1] is None
        zero = Decimal(0)
        _run(target, cost_model=_SameRates(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero))
        with localcontext(rounding=ROUND_FLOOR):
            _run(target)
        _run(target, cash={Currency.KRW: Decimal(-5)})
        assert len(calls) == 2


class _ZeroAgain(ZeroCostModel):
    """ZeroCostModel의 하위 클래스. Python 경로로 돈다."""
