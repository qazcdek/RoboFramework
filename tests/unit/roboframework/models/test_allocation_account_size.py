"""실제 계좌 크기에 맞춘 학습의 틀과 새 후보의 몫 자르기 테스트(I73). PyTorch를 가져오는 것은 새 프로세스에서 돌린다.

@doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
"""

import importlib.util
import json
import math
import random
import subprocess
import sys
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import ZeroCostModel, allocate
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    AllocationDecision,
    GrpoSettings,
    TargetWeights,
    allocation_state,
    limit_new_portfolio,
)
from roboframework.models.allocation_policy import _settings_document

from .test_allocation_policy import inputs


def _decision(cash: str = "0", **weights: str) -> AllocationDecision:
    return AllocationDecision(
        weights={name: Decimal(value) for name, value in weights.items()},
        cash=Decimal(cash),
        settings={"a": {"speed": 0.5}},
    )


class TestLimitNewPortfolio:
    """새 후보의 몫: 없음은 같은 객체, 하한·상한, 60일 뒤, 남은 몫 나누기, 다른 비중이 모두 0, 합이 정확히 1.

    @doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
    """

    def test_no_candidate_returns_the_same_object(self) -> None:
        decision = _decision("0.1", a="0.5", b="0.4")
        assert limit_new_portfolio(decision) is decision
        assert limit_new_portfolio(decision, None, 500) is decision

    def test_inside_the_range_is_unchanged(self) -> None:
        decision = _decision("0.1", a="0.5", b="0.2", new="0.2")
        assert limit_new_portfolio(decision, "new", 3) is decision

    def test_cap_gives_the_rest_to_the_others(self) -> None:
        decision = _decision("0.1", a="0.3", b="0.1", new="0.5")
        limited = limit_new_portfolio(decision, "new", 10)
        assert limited.weights["new"] == Decimal("0.25")
        # 넘친 0.25를 a와 b에 3:1로.
        assert limited.weights["a"] == Decimal("0.4875")
        assert limited.weights["b"] == Decimal("0.1625")
        assert limited.cash == Decimal("0.1")
        assert list(limited.weights) == ["a", "b", "new"]
        assert limited.settings == decision.settings

    def test_cap_goes_to_cash_when_the_others_are_zero(self) -> None:
        decision = _decision("0.2", a="0", new="0.8")
        limited = limit_new_portfolio(decision, "new", 100)
        assert limited.weights == {"a": Decimal("0"), "new": Decimal("0.25")}
        assert limited.cash == Decimal("0.75")

    def test_floor_takes_from_the_others_and_cash(self) -> None:
        decision = _decision("0.2", a="0.6", b="0.15", new="0.05")
        limited = limit_new_portfolio(decision, "new", 0)
        assert limited.weights["new"] == Decimal("0.15")
        # 모자란 0.1을 a, b, 현금(0.6, 0.15, 0.2)에서 그 비중대로.
        assert limited.weights["a"] == Decimal("0.536842")
        assert limited.weights["b"] == Decimal("0.134210")
        assert sum(limited.weights.values(), limited.cash) == 1
        assert limited.cash < decision.cash

    def test_after_the_floor_days_only_the_cap(self) -> None:
        decision = _decision("0.2", a="0.75", new="0.05")
        assert limit_new_portfolio(decision, "new", 59).weights["new"] == Decimal("0.15")
        assert limit_new_portfolio(decision, "new", 60) is decision
        zero = _decision("0.25", a="0.75", new="0")
        assert limit_new_portfolio(zero, "new", 60) is zero
        assert limit_new_portfolio(zero, "new", 1).weights["new"] == Decimal("0.15")

    def test_random_decisions(self) -> None:
        draw = random.Random(7)
        for _ in range(500):
            shares = [draw.random() * draw.choice((0, 1, 1)) for _ in range(4)]
            decision = AllocationDecision.from_shares(
                {name: value / (sum(shares) + draw.random() + 1e-9) for name, value in zip("abcn", shares, strict=True)}
            )
            days = draw.randrange(0, 120)
            limited = limit_new_portfolio(decision, "n", days)
            assert sum(limited.weights.values(), limited.cash) == 1
            low = Decimal("0.15") if days < 60 else Decimal(0)
            assert low <= limited.weights["n"] <= Decimal("0.25")
            assert all(value >= 0 for value in limited.weights.values()) and limited.cash >= 0
            for name in "abc":
                # 넘치면 다른 것이 늘고, 모자라면 줄어든다(한 걸음의 내림까지).
                if limited.weights["n"] < decision.weights["n"]:
                    assert limited.weights[name] >= decision.weights[name]
                elif limited.weights["n"] > decision.weights["n"]:
                    assert limited.weights[name] <= decision.weights[name]

    def test_rejects(self) -> None:
        decision = _decision("0.1", a="0.5", b="0.4")
        with pytest.raises(ValueError):
            limit_new_portfolio(decision, "missing", 0)
        with pytest.raises(ValueError):
            limit_new_portfolio(decision, "a", -1)
        with pytest.raises(TypeError):
            limit_new_portfolio(decision, "a", True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            limit_new_portfolio(decision, "a", 0, floor=Decimal("0.3"), cap=Decimal("0.2"))
        with pytest.raises(TypeError):
            limit_new_portfolio({"a": 1}, "a", 0)  # type: ignore[arg-type]


class TestStartingEquity:
    """시작 금액의 설정: 같은 씨앗이면 같고, 범위 안에서 만 원 단위, 판 2만, 없으면 저장에 칸이 없다.

    @doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
    """

    def test_default_is_none_and_not_saved(self) -> None:
        settings = GrpoSettings()
        assert settings.starting_equity is None
        assert settings.draw_starting_equity(3) is None
        document = _settings_document(settings)
        assert "starting_equity" not in document
        assert document == {key: value for key, value in asdict(settings).items() if key != "starting_equity"}

    def test_draws_are_repeatable_and_in_range(self) -> None:
        settings = GrpoSettings(state_version=2, starting_equity=(7_000_000, 30_000_000))
        draws = [settings.draw_starting_equity(seed) for seed in range(400)]
        assert draws == [settings.draw_starting_equity(seed) for seed in range(400)]
        assert all(7_000_000 <= amount <= 30_000_000 and amount % 10_000 == 0 for amount in draws)
        assert len(set(draws)) > 300
        # 로그로 고르게: 가운데(기하 평균) 아래가 반쯤이다.
        middle = math.sqrt(7_000_000 * 30_000_000)
        assert 0.4 < sum(amount < middle for amount in draws) / len(draws) < 0.6
        assert settings.draw_starting_equity("round-1") == settings.draw_starting_equity("round-1")

    def test_one_amount(self) -> None:
        settings = GrpoSettings(state_version=2, starting_equity=(10_000_000, 10_000_000))
        assert {settings.draw_starting_equity(seed) for seed in range(20)} == {10_000_000}

    def test_saved_as_a_list_and_read_back(self) -> None:
        settings = GrpoSettings(state_version=2, starting_equity=(7_000_000, 30_000_000))
        document = json.loads(json.dumps(_settings_document(settings)))
        assert document["starting_equity"] == [7_000_000, 30_000_000]
        assert GrpoSettings(**document) == settings

    def test_rejects(self) -> None:
        with pytest.raises(ValueError):
            GrpoSettings(starting_equity=(7_000_000, 30_000_000))
        with pytest.raises(ValueError):
            GrpoSettings(state_version=2, starting_equity=(30_000_000, 7_000_000))
        with pytest.raises(ValueError):
            GrpoSettings(state_version=2, starting_equity=(0, 7_000_000))
        with pytest.raises(TypeError):
            GrpoSettings(state_version=2, starting_equity=(7e6, 3e7))  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            GrpoSettings(state_version=2, starting_equity=(1, 2, 3))  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            GrpoSettings(state_version=2, starting_equity=(1, 2)).draw_starting_equity(1.5)  # type: ignore[arg-type]


# 한 주 값이 정해진 가짜 포트폴리오 셋. 비싼 종목이 섞여 작은 계좌는 정수 주식으로 덜 담는다.
_PRICES = {
    "a": (Decimal("410000"), Decimal("23000"), Decimal("97000")),
    "b": (Decimal("180000"), Decimal("660000")),
    "c": (Decimal("51000"), Decimal("1240000"), Decimal("8800"), Decimal("305000")),
}


def _stock(portfolio: str, number: int) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{ord(portfolio):03d}{number:03d}", asset_class=AssetClass.STOCK)


def _run(decision: AllocationDecision, equity: Decimal, gain: Decimal) -> tuple[Decimal, Decimal, Decimal]:
    """한 기간: 결정대로 정수 주식을 사고(0.5% 건너뛰기), 모든 종목이 gain만큼 오른다. (든 현금, 못 산 몫, 보상)."""
    weights: dict[Instrument, Decimal] = {}
    prices: dict[Instrument, Decimal] = {}
    for portfolio, share in decision.weights.items():
        stocks = _PRICES[portfolio]
        for number, price in enumerate(stocks):
            stock = _stock(portfolio, number)
            weights[stock] = (share / len(stocks)).quantize(Decimal("0.000001"), rounding="ROUND_DOWN")
            prices[stock] = price
    target = TargetWeights(as_of=datetime(2024, 1, 2, tzinfo=UTC), weights=weights, cash={Currency.KRW: 1 - sum(weights.values(), Decimal(0))})
    result = allocate(
        target=target, holdings={}, cash={Currency.KRW: equity}, prices=prices, cost_model=ZeroCostModel()
    )
    held_cash = result.cash[Currency.KRW] / equity
    unbought = sum((weights[stock] for stock in weights if weights[stock] > 0 and stock not in result.target_shares), Decimal(0))
    after = result.cash[Currency.KRW] + sum(
        (quantity * prices[stock] * (1 + gain) for stock, quantity in result.target_shares.items()), Decimal(0)
    )
    return held_cash, unbought, after / equity - 1


class TestAccountFriction:
    """큰 계좌에 맞는 배분안을 작은 계좌에 쓰면 남는 현금과 못 산 몫이 보상에 그대로 든다(가짜 자료).

    @doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
    """

    def test_small_account_keeps_more_cash_and_earns_less(self) -> None:
        decision = _decision("0.1", a="0.4", b="0.3", c="0.2")
        gain = Decimal("0.05")
        large = _run(decision, Decimal("1000000000"), gain)
        small = _run(decision, Decimal("7000000"), gain)
        assert large[0] < Decimal("0.11") and large[1] == 0
        assert small[0] > large[0] + Decimal("0.05")
        assert small[1] > 0
        # 보상은 담긴 몫만큼만 오른다: 덜 담은 몫 × 오름만큼 낮다.
        assert small[2] < large[2]
        assert float(small[2]) == pytest.approx(float((1 - small[0]) * gain), abs=1e-9)
        assert float(large[2]) == pytest.approx(float((1 - large[0]) * gain), abs=1e-9)

    def test_the_gap_shrinks_as_the_account_grows(self) -> None:
        decision = _decision("0.1", a="0.4", b="0.3", c="0.2")
        cash = [_run(decision, Decimal(amount), Decimal("0.05"))[0] for amount in (7_000_000, 30_000_000, 300_000_000)]
        assert cash[0] > cash[1] > cash[2]

    def test_version_two_policy_sees_the_account(self) -> None:
        decision = _decision("0.1", a="0.4", b="0.3", c="0.2")
        states = []
        for amount in (7_000_000, 1_000_000_000):
            held_cash, unbought, _ = _run(decision, Decimal(amount), Decimal("0.05"))
            given = inputs(equity=Decimal(amount), held_cash=held_cash, unbought=unbought)
            states.append((allocation_state(given, version=1), allocation_state(given, version=2)))
        # 판 1은 같은 상태, 판 2는 금액과 든 현금으로 다른 상태.
        assert states[0][0] == states[1][0]
        assert states[0][1] != states[1][1]


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_training_cases_pass_in_a_new_process() -> None:
    """작은 가짜 자료로 몇 바퀴 배우고 저장해 읽는 경우. PyTorch를 새 프로세스에서 가져온다.

    @doc: knowledge/semantic/design/Portfolio.md#1112-실제-계좌-크기에-맞춘-학습과-새-후보의-몫
    """
    cases = Path(__file__).with_name("allocation_account_size_cases.py")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        capture_output=True,
        text=True,
        cwd=Path(__file__).parents[4],
    )
    assert run.returncode == 0, run.stdout + run.stderr
