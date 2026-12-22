"""3층(운용 층)의 입출력 값, 추상 클래스, 단순한 규칙 둘.

@doc: knowledge/semantic/design/Portfolio.md#11-운용-층
"""

import random
from decimal import Decimal
from typing import Any

import pytest

from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationRule,
    EqualWeightRule,
    InverseVolatilityRule,
    MarketState,
    ModelError,
    PortfolioInput,
    TradeCosts,
    report_volatility,
)
from roboframework.models.hyperparameters import BAND_UPPER, REBALANCE, SPEED

COSTS = TradeCosts(buy=0.00015, sell=0.00215)
DECLARED = (REBALANCE, BAND_UPPER, SPEED)


def _window(day_count: int, volatility: float | None) -> dict[str, Any]:
    """명세의 창 하나(backtest의 make_report와 같은 모양에서 쓰는 키만)."""
    return {"day_count": day_count, "volatility": volatility}


def _report(volatility: float | None, after_days: int = 100) -> dict[str, Any]:
    """실제 명세처럼 기간마다 all, recent_252, recent_60 창이 있고 날 수는 창 안에 있다."""
    after = None
    if after_days:
        after = {
            "all": _window(after_days, volatility),
            "recent_252": _window(min(after_days, 252), volatility),
            "recent_60": _window(min(after_days, 60), volatility),
        }
    before = {
        "all": _window(300, 0.05),
        "recent_252": _window(252, 0.05),
        "recent_60": _window(60, 0.05),
    }
    return {"after_choice": after, "before_choice": before}


def _portfolio(weight: str, volatility: float | None = 0.01, **changes: Any) -> PortfolioInput:
    values: dict[str, Any] = dict(
        report=_report(volatility),
        weight=Decimal(weight),
        settings={"rebalance": "band", "speed": 0.2},
        hyperparameters=DECLARED,
    ) | changes
    return PortfolioInput(**values)


def _inputs(portfolios: dict[str, PortfolioInput], cash: str = "0") -> AllocationInputs:
    return AllocationInputs(
        portfolios=portfolios,
        cash=Decimal(cash),
        market=MarketState(index_volatility=0.2, trend=0.1, average_correlation=0.3),
        risk_free=0.0001,
        costs=COSTS,
    )


class TestValues:
    """11.1과 11.2의 값 검사.

    @doc: knowledge/semantic/design/Portfolio.md#111-받는-것
    """

    def test_inputs_sum_exactly_one(self) -> None:
        _inputs({"a": _portfolio("0.6")}, cash="0.4")
        with pytest.raises(ValueError, match="exactly 1"):
            _inputs({"a": _portfolio("0.6")}, cash="0.3")
        with pytest.raises(ValueError, match="at least one"):
            _inputs({}, cash="1")

    def test_settings_must_be_declared_and_valid(self) -> None:
        with pytest.raises(ValueError, match="undeclared"):
            _portfolio("1", settings={"uncalibrated": "skip"})
        with pytest.raises(ValueError):
            _portfolio("1", settings={"speed": 2.0})
        with pytest.raises(TypeError):
            _portfolio("1", weight=0.5)

    def test_decision(self) -> None:
        decision = AllocationDecision.from_shares({"a": 1 / 3, "b": 1 / 3})
        assert decision.weights == {"a": Decimal("0.333333"), "b": Decimal("0.333333")}
        assert decision.cash == Decimal("0.333334")
        with pytest.raises(ValueError, match="more than 1"):
            AllocationDecision.from_shares({"a": 0.7, "b": 0.4})
        with pytest.raises(ValueError, match="exactly 1"):
            AllocationDecision(weights={"a": Decimal("0.5")}, cash=Decimal("0.4"), settings={})


class TestRules:
    """11.3의 단순한 규칙 둘.

    @doc: knowledge/semantic/design/Portfolio.md#113-단순한-규칙-둘
    """

    def test_equal_weight(self) -> None:
        inputs = _inputs({"a": _portfolio("0.5"), "b": _portfolio("0.2"), "c": _portfolio("0.3")})
        decision = EqualWeightRule().decide(inputs)
        assert decision.weights == dict.fromkeys("abc", Decimal("0.333333"))
        assert decision.cash == Decimal("0.000001")
        assert decision.settings["a"] == {"rebalance": "band", "speed": 0.2}

    def test_cash_share(self) -> None:
        inputs = _inputs({"a": _portfolio("1")})
        decision = EqualWeightRule(cash_share=Decimal("0.25")).decide(inputs)
        assert decision.weights == {"a": Decimal("0.75")} and decision.cash == Decimal("0.25")
        with pytest.raises(ValueError):
            EqualWeightRule(cash_share=Decimal(1))

    def test_inverse_volatility(self) -> None:
        inputs = _inputs({"a": _portfolio("0.5", 0.01), "b": _portfolio("0.5", 0.02)})
        decision = InverseVolatilityRule().decide(inputs)
        assert decision.weights == {"a": Decimal("0.666666"), "b": Decimal("0.333333")}
        assert decision.cash == Decimal("0.000001")

    def test_unknown_volatility_gets_equal_share(self) -> None:
        inputs = _inputs(
            {
                "a": _portfolio("0.25", 0.01),
                "b": _portfolio("0.25", 0.03),
                "c": _portfolio("0.25", None, report=None),
                "d": _portfolio("0.25", 0.0),
            }
        )
        decision = InverseVolatilityRule().decide(inputs)
        assert decision.weights["c"] == decision.weights["d"] == Decimal("0.25")
        assert decision.weights["a"] == Decimal("0.375")
        assert decision.weights["b"] == Decimal("0.125")

    def test_new_portfolio_uses_volatility_before_choice(self) -> None:
        # 고른 뒤의 날 수는 after_choice.all.day_count로 본다(E737).
        assert report_volatility(_report(0.01, after_days=100)) == 0.01
        assert report_volatility(_report(0.01, after_days=60)) == 0.01
        assert report_volatility(_report(0.01, after_days=59)) == 0.05
        assert report_volatility(_report(0.01, after_days=0)) == 0.05
        assert report_volatility(None) is None

    @pytest.mark.parametrize("seed", range(5))
    @pytest.mark.parametrize("rule", [EqualWeightRule(), InverseVolatilityRule(cash_share=Decimal("0.1"))])
    def test_sum_one_and_names_do_not_matter(self, seed: int, rule: AllocationRule) -> None:
        rng = random.Random(seed)
        count = rng.randrange(1, 9)
        raw = [rng.random() for _ in range(count + 1)]
        weights = [Decimal(repr(value / sum(raw))).quantize(Decimal("0.000001")) for value in raw]
        weights[-1] = 1 - sum(weights[:-1], Decimal(0))
        volatilities = [rng.choice([None, rng.uniform(0.005, 0.03)]) for _ in range(count)]
        items = [_portfolio(str(w), v) for w, v in zip(weights[:-1], volatilities, strict=True)]
        first = rule.decide(_inputs({f"p{n}": item for n, item in enumerate(items)}, str(weights[-1])))
        assert first.cash >= 0
        assert sum(first.weights.values(), first.cash) == 1
        # 이름과 자리를 바꿔도 같은 포트폴리오는 같은 비중을 받는다.
        order = list(range(count))
        rng.shuffle(order)
        renamed = {f"x{n}": items[n] for n in order}
        second = rule.decide(_inputs(renamed, str(weights[-1])))
        for n in range(count):
            assert second.weights[f"x{n}"] == first.weights[f"p{n}"]
        assert second.cash == first.cash


class _Picky(AllocationRule):
    def __init__(self, settings: dict[str, Any]) -> None:
        self._settings = settings

    @property
    def name(self) -> str:
        return "picky"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        return AllocationDecision.from_shares(
            dict.fromkeys(inputs.portfolios, 1 / len(inputs.portfolios)), self._settings
        )


class TestPublicChecks:
    """AllocationRule.decide의 결과 검사와 하이퍼파라미터의 가림.

    @doc: knowledge/semantic/design/Portfolio.md#112-내는-것
    """

    def test_settings_are_masked_and_filled(self) -> None:
        inputs = _inputs({"a": _portfolio("1")})
        decision = _Picky({"a": {"band_upper": 3.0}}).decide(inputs)
        assert decision.settings["a"] == {"rebalance": "band", "speed": 0.2, "band_upper": 3.0}
        with pytest.raises(ModelError, match="undeclared"):
            _Picky({"a": {"uncalibrated": "skip"}}).decide(inputs)
        with pytest.raises(ModelError):
            _Picky({"a": {"speed": 7.0}}).decide(inputs)
        with pytest.raises(ModelError, match="unknown portfolios"):
            _Picky({"z": {}}).decide(inputs)

    def test_locked_settings_cannot_change(self) -> None:
        inputs = _inputs({"a": _portfolio("1", settings_locked_days=5)})
        assert _Picky({}).decide(inputs).settings["a"] == {"rebalance": "band", "speed": 0.2}
        with pytest.raises(ModelError, match="cannot change"):
            _Picky({"a": {"speed": 0.5}}).decide(inputs)

    def test_weights_for_every_portfolio(self) -> None:
        class Missing(_Picky):
            def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
                return AllocationDecision.from_shares({"a": 0.5})

        with pytest.raises(ModelError, match="every portfolio"):
            Missing({}).decide(_inputs({"a": _portfolio("0.5"), "b": _portfolio("0.5")}))
        with pytest.raises(TypeError):
            EqualWeightRule().decide("inputs")  # type: ignore[arg-type]
