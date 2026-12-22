"""Rust 확장 모듈과 대체 구현의 allocate_shares가 공개 함수 allocate와 자리·지수까지 같은지 본다.

@doc: knowledge/semantic/design/Native.md#7-테스트
"""

import importlib.util
import random
from datetime import UTC, datetime
from decimal import ROUND_FLOOR, Decimal, InvalidOperation, localcontext

import pytest

from roboframework import _native_fallback
from roboframework.allocation import RateCostModel, ZeroCostModel, allocate
from roboframework.allocation.allocator import _PRECISION, _instruments_to_allocate
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights

HAS_RUST = importlib.util.find_spec("roboframework_native") is not None
AS_OF = datetime(2026, 1, 5, tzinfo=UTC)
RATES = (Decimal("0.00015"), Decimal("0.00015"), Decimal("0.002"))


def _modules():
    yield pytest.param(_native_fallback, id="python")
    if HAS_RUST:
        import roboframework_native

        yield pytest.param(roboframework_native, id="rust")
    else:
        yield pytest.param(None, id="rust", marks=pytest.mark.skip("Rust module not installed"))


MODULES = list(_modules())


def _stock(number: int) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)


def _price(rng: random.Random) -> Decimal:
    draw = rng.random()
    if draw < 0.5:
        return Decimal(rng.randint(500, 500_000))
    if draw < 0.7:
        # 배율을 적용한 평가 가격처럼 60자리까지 가는 값.
        with localcontext(prec=_PRECISION):
            return Decimal(rng.randint(10**5, 10**7)) * 3 / 7
    if draw < 0.85:
        return Decimal(rng.randint(1, 10**6)).scaleb(rng.randint(-3, 3))
    return Decimal(f"{rng.randint(1, 99_999)}.{rng.randint(0, 99):02d}")


def _cash(rng: random.Random) -> Decimal:
    draw = rng.random()
    if draw < 0.15:
        return Decimal(0)
    if draw < 0.4:
        with localcontext(prec=_PRECISION):
            return Decimal(rng.randint(10**6, 10**10)) / 3
    if draw < 0.5:
        return Decimal("0E-7")
    return Decimal(rng.randint(0, 10**10)).scaleb(rng.choice([0, 0, -2, -5, 1]))


def _scenario(rng: random.Random):
    """무작위 보유, 목표, 가격, 현금, 기준, 비용 모델."""
    count = rng.randint(1, 12)
    instruments = [_stock(number) for number in range(count)]
    held = {i: rng.choice([0, 0, rng.randint(1, 5_000)]) for i in instruments}
    held = {i: quantity for i, quantity in held.items() if quantity}
    prices = {i: _price(rng) for i in instruments}
    chosen = [i for i in instruments if rng.random() < 0.6]
    raw = [Decimal(rng.randint(0, 1000)) for _ in chosen]
    total = sum(raw, Decimal(0)) or Decimal(1)
    # 현금을 거의 남기지 않아 비용 때문에 매수를 줄이는 길도 자주 지나게 한다.
    scale = Decimal(rng.choice(["1", "1", "0.97", "0.5"]))
    weights = {
        i: (w * scale / total).quantize(Decimal("1e-20"), rounding=ROUND_FLOOR)
        for i, w in zip(chosen, raw, strict=True)
    }
    target = TargetWeights(
        as_of=AS_OF,
        weights=weights,
        cash={Currency.KRW: 1 - sum(weights.values(), Decimal(0))},
    )
    kept = frozenset(i for i in instruments if rng.random() < 0.2)
    skip = Decimal(rng.choice(["0", "0.005", "0.001", "0.05", "1"]))
    costs = rng.choice([None, RATES, (Decimal("0.0001234567"), Decimal("0.0003"), Decimal("0"))])
    return target, held, prices, _cash(rng), skip, kept, costs


def _arguments(target, held, prices, cash, skip, kept, costs, precision=_PRECISION):
    order = _instruments_to_allocate(target, held)
    return order, (
        precision,
        cash,
        [held.get(i, 0) for i in order],
        [prices[i] for i in order],
        [target.weights.get(i, Decimal(0)) for i in order],
        [i in kept and held.get(i, 0) > 0 for i in order],
        skip,
        costs,
    )


def _exact(value: Decimal):
    return value.as_tuple()


@pytest.mark.parametrize("module", MODULES)
def test_same_as_allocate(module) -> None:
    """무작위 입력 여러 벌에서 allocate의 trades(차례 포함), total_cost, cash와 자리·지수까지 같다.

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    rng = random.Random(14)
    for _ in range(400):
        target, held, prices, cash, skip, kept, costs = _scenario(rng)
        model = ZeroCostModel() if costs is None else RateCostModel(
            buy_fee_rate=costs[0], sell_fee_rate=costs[1], sell_tax_rate=costs[2]
        )
        order, arguments = _arguments(target, held, prices, cash, skip, kept, costs)
        try:
            expected = allocate(
                target=target,
                holdings=held,
                cash={Currency.KRW: cash},
                prices=prices,
                cost_model=model,
                skip_threshold=skip,
                kept=kept,
            )
        except ValueError as error:
            with pytest.raises(ValueError) as raised:
                module.allocate_shares(*arguments)
            assert str(raised.value) == str(error)
            continue
        trades, total_cost, after = module.allocate_shares(*arguments)
        assert [(order[index], change) for index, change in trades] == list(
            expected.trades.items()
        )
        assert _exact(total_cost) == _exact(expected.total_cost)
        assert _exact(after) == _exact(expected.cash[Currency.KRW])


def test_scenarios_reach_every_path(monkeypatch) -> None:
    """위 무작위 입력이 매수를 줄이는 길, 건너뛰기, 그대로 두기를 모두 지난다.

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    reached = {"reduced": 0, "skipped": 0, "kept": 0}
    reduce = _native_fallback._largest_affordable
    desire = _native_fallback._desired_shares

    def reduced(*arguments):
        reached["reduced"] += 1
        return reduce(*arguments)

    def desired(weight, holding, price, value, skip_threshold):
        shares = desire(weight, holding, price, value, skip_threshold)
        reached["skipped"] += weight != 0 and shares == holding > 0
        return shares

    monkeypatch.setattr(_native_fallback, "_largest_affordable", reduced)
    monkeypatch.setattr(_native_fallback, "_desired_shares", desired)
    rng = random.Random(14)
    for _ in range(400):
        _, arguments = _arguments(*_scenario(rng))
        reached["kept"] += any(arguments[5])
        try:
            _native_fallback.allocate_shares(*arguments)
        except ValueError:
            continue
    assert min(reached.values()) >= 10, reached


@pytest.mark.skipif(not HAS_RUST, reason="Rust module not installed")
def test_rust_matches_python_at_small_precision() -> None:
    """정밀도가 작아 거의 모든 더하기·곱하기·나누기가 반올림될 때도 Rust와 대체 구현이 같다.

    @doc: knowledge/semantic/design/Native.md#94-십진-계산
    """
    import roboframework_native

    rng = random.Random(15)
    for _ in range(400):
        precision = rng.randint(3, 12)
        scenario = _scenario(rng)
        _, arguments = _arguments(*scenario, precision=precision)
        results = []
        for module in (_native_fallback, roboframework_native):
            try:
                trades, total_cost, after = module.allocate_shares(*arguments)
                results.append((trades, _exact(total_cost), _exact(after)))
            except InvalidOperation as error:
                # 오류 메시지의 글은 같지 않아도 된다(4절).
                results.append((type(error),))
            except ValueError as error:
                results.append((type(error), str(error)))
        assert results[0] == results[1]


@pytest.mark.parametrize("module", MODULES)
def test_sell_costs_over_cash(module) -> None:
    """매도 비용이 매도 금액과 현금을 넘으면 allocator._sell과 같은 메시지의 ValueError.

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    # RateCostModel은 매도율의 합이 1 이상인 것을 받지 않으므로 allocate로는 닿지 않는 길이다.
    rates = (Decimal(0), Decimal("0.6"), Decimal("0.41"))
    with pytest.raises(ValueError) as raised:
        module.allocate_shares(
            _PRECISION, Decimal(0), [10], [Decimal(100)], [Decimal(0)], [False], Decimal(0), rates
        )
    assert str(raised.value) == "sell costs exceed sell proceeds and KRW cash by 10.00"


@pytest.mark.parametrize("module", MODULES)
def test_quotient_too_large(module) -> None:
    """정수 나눗셈의 몫이 정밀도보다 길면 decimal.InvalidOperation.

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    with pytest.raises(InvalidOperation):
        module.allocate_shares(
            3, Decimal(10**6), [0], [Decimal(1)], [Decimal(1)], [False], Decimal(0), None
        )


@pytest.mark.parametrize("module", MODULES)
def test_share_count_limit(module) -> None:
    """목표 주식 수가 2**127 이상이면 ValueError(Rust가 i128로 세는 한계).

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    with pytest.raises(ValueError, match="2\\*\\*127"):
        module.allocate_shares(
            60, Decimal(10**45), [0], [Decimal("1E-10")], [Decimal(1)], [False], Decimal(0), None
        )


GOOD = (_PRECISION, Decimal(100), [1], [Decimal(10)], [Decimal("0.5")], [False], Decimal(0), None)


@pytest.mark.parametrize("module", MODULES)
@pytest.mark.parametrize(
    ("position", "value", "error"),
    [
        (0, 0, ValueError),
        (1, Decimal(-1), ValueError),
        (1, Decimal("NaN"), ValueError),
        (1, 100, TypeError),
        (2, [-1], ValueError),
        (2, [True], TypeError),
        (2, [1.0], TypeError),
        (2, [2**127], ValueError),
        (3, [Decimal(0)], ValueError),
        (3, [Decimal("Infinity")], ValueError),
        (3, [10.0], TypeError),
        (4, [Decimal("-0.5")], ValueError),
        (4, [Decimal("0.5"), Decimal("0.5")], ValueError),
        (5, [1], TypeError),
        (6, Decimal(-1), ValueError),
        (7, [Decimal(0)] * 3, TypeError),
        (7, (Decimal(0), Decimal(0)), ValueError),
        (7, (Decimal(0), Decimal(-1), Decimal(0)), ValueError),
        (7, (Decimal(0), 0.1, Decimal(0)), TypeError),
    ],
)
def test_bad_input(module, position, value, error) -> None:
    """잘못된 정밀도, 값, 길이, 타입에서 정한 예외.

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    arguments = list(GOOD)
    arguments[position] = value
    with pytest.raises(error):
        module.allocate_shares(*arguments)


@pytest.mark.parametrize("module", MODULES)
def test_good_input(module) -> None:
    """작은 입력의 결과: 0.5 × 110원 = 55원 → 5주, 매수 4주.

    @doc: knowledge/semantic/design/Native.md#95-allocate_shares
    """
    trades, total_cost, after = module.allocate_shares(*GOOD)
    assert trades == [(0, 4)]
    assert _exact(total_cost) == _exact(Decimal(0))
    assert after == Decimal(60)
