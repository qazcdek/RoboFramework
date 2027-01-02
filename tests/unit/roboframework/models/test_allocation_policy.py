"""3층의 숫자 묶음과 GRPO 정책 테스트. PyTorch를 가져오는 것은 새 프로세스에서 돌린다.

@doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
"""

import importlib.util
import math
import subprocess
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from roboframework.models import (
    AdvantageMode,
    AllocationDecision,
    AllocationInputs,
    AllocationState,
    GroupOutcome,
    GrpoSettings,
    MarketState,
    PolicySample,
    PortfolioInput,
    TradeCosts,
    allocation_state,
    shaved_mean,
)
from roboframework.models.allocation_state import (
    OVERALL_SIZE,
    PORTFOLIO_SIZE,
    overall_numbers,
    overall_size,
    portfolio_numbers,
)
from roboframework.models.hyperparameters import BAND_UPPER, REBALANCE, SPEED

COSTS = TradeCosts(buy=0.00015, sell=0.00215)


def _stats(volatility: float, mean: float = 0.0004, error: float = 0.0002) -> dict[str, Any]:
    return {
        "day_count": 120,
        "net_return": {"mean": mean, "error": error, "kept_mean": mean / 2},
        "market_adjusted": {"mean": mean / 2, "error": error, "kept_mean": 0.0},
        "volatility": volatility,
        "annual_cost": 0.05,
        "annual_turnover": 20.0,
        "max_drawdown": 0.1,
        "rank_correlation": None,
    }


def report(portfolio: str, volatility: float, correlations: tuple = ()) -> dict[str, Any]:
    """실제 명세(6.2)와 같은 모양의 명세.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    windows = {
        name: _stats(volatility) for name in ("all", "recent_252", "recent_60")
    }
    return {
        "portfolio": portfolio,
        "trial_count": 3,
        "is_new": False,
        "holdings": {"stock_share": 0.9, "count": 15, "largest_weight": 0.08},
        "outlook": None,
        "after_choice": windows,
        "before_choice": windows,
        "correlations": [
            {"portfolio": other, "value": value, "day_count": 60, "source": "returns"}
            for other, value in correlations
        ],
    }


def inputs(
    names: tuple[str, ...] = ("a", "b", "c"), order: tuple[int, ...] = (0, 1, 2), **account: Any
) -> AllocationInputs:
    """포트폴리오 셋. names로 이름을, order로 넘기는 자리를 바꾼다. account는 계좌의 실제 상태(equity 등)다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    portfolios = [
        PortfolioInput(
            report=report("A", 0.01, (("B", 0.5), ("C", -0.2))),
            weight=Decimal("0.4"),
            settings={"rebalance": "band", "speed": 0.5},
            hyperparameters=(REBALANCE, SPEED),
            surprise=(-0.0002, 0.001),
        ),
        PortfolioInput(
            report=report("B", 0.02, (("A", 0.5),)),
            weight=Decimal("0.3"),
            settings={"band_upper": 2.0},
            hyperparameters=(BAND_UPPER,),
            settings_locked_days=10,
        ),
        PortfolioInput(report=None, weight=Decimal("0.2"), settings={}),
    ]
    return AllocationInputs(
        portfolios={names[number]: portfolios[number] for number in order},
        cash=Decimal("0.1"),
        market=MarketState(index_volatility=0.18, trend=None, average_correlation=0.3),
        risk_free=0.0001,
        costs=COSTS,
        **account,
    )


class TestState:
    """숫자 묶음: 길이, 없음 표시, 크기 맞춤, 깎은 평균, 상관, 이름과 자리.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def test_sizes_and_missing_marks(self) -> None:
        state = allocation_state(inputs())
        assert isinstance(state, AllocationState)
        assert all(len(row) == PORTFOLIO_SIZE for row in state.portfolios)
        assert len(state.overall) == OVERALL_SIZE
        # 시장 상태: 값과 없음 표시. 추세를 모른다.
        assert state.overall[:6] == (0.18, 0.0, 0.0, 1.0, 0.3, 0.0)
        assert state.overall[6:] == pytest.approx((0.0252, 0.1, math.log(3), COSTS.round_trip))
        empty = portfolio_numbers(PortfolioInput(report=None, weight=Decimal(0), settings={}))
        # 명세가 없으면 앞의 값마다 0과 없음 표시 1이다(비중과 잠긴 날은 안다).
        pairs = list(zip(empty[0:86:2], empty[1:86:2], strict=True))
        assert pairs[-3:] == [(0.0, 0.0), (0.0, 1.0), (0.0, 0.0)]
        assert all(pair == (0.0, 1.0) for pair in pairs[:-3])
        # 하이퍼파라미터는 어휘 여섯 모두 가려진다.
        assert sum(empty[86:]) == 6

    def test_scaling_and_shaving(self) -> None:
        row = portfolio_numbers(inputs().portfolios["a"])
        # after_choice.recent_60의 kept_mean × 252, 변동성 × √252, 회전율 ln(1 + x), 날 수 ln(1 + x).
        assert row[0] == pytest.approx(0.0002 * 252)
        assert row[6] == pytest.approx(0.01 * math.sqrt(252))
        assert row[10] == pytest.approx(math.log1p(20.0))
        assert row[18] == pytest.approx(math.log1p(120))
        # before_choice.all의 kept_mean 자리는 깎은 평균이다.
        assert row[40] == pytest.approx((0.0004 - 0.0002 * math.sqrt(2 * math.log(3))) * 252)
        assert row[40] != pytest.approx(0.0002 * 252)
        assert shaved_mean(0.0001, 0.0002, 9) == 0.0
        assert shaved_mean(-0.0001, 0.0002, 9) == -0.0001
        assert shaved_mean(0.0004, 0.0002, 1) == 0.0004
        assert shaved_mean(None, 0.0002, 9) is None

    def test_shared_correlation(self) -> None:
        given = inputs()
        a = portfolio_numbers(given.portfolios["a"], [given.portfolios["b"], given.portfolios["c"]])
        b = portfolio_numbers(given.portfolios["b"], [given.portfolios["a"], given.portfolios["c"]])
        # a는 B(0.3)와 0.5, C는 명세가 없어 ID를 모른다. b는 A(0.4)와 0.5다.
        assert a[82:84] == (pytest.approx(0.5), 0.0)
        assert b[82:84] == (pytest.approx(0.5), 0.0)
        alone = portfolio_numbers(given.portfolios["c"], [given.portfolios["a"]])
        assert alone[82:84] == (0.0, 1.0)

    def test_names_and_places_do_not_matter(self) -> None:
        first = allocation_state(inputs())
        other = allocation_state(inputs(("x", "y", "z"), (2, 0, 1)))
        assert first.portfolios == other.portfolios
        assert first.overall == other.overall
        rename = dict(zip(("a", "b", "c"), ("x", "y", "z"), strict=True))
        assert tuple(rename[name] for name in first.names) == other.names

    def test_rejects(self) -> None:
        with pytest.raises(TypeError):
            allocation_state("inputs")  # type: ignore[arg-type]


class TestStateVersions:
    """상태 판: 판 1은 계좌 상태를 읽지 않고, 판 2는 그 셋을 값과 없음 표시로 더한다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    def test_version_one_ignores_the_account(self) -> None:
        plain = allocation_state(inputs())
        given = inputs(equity=Decimal("30000000"), held_cash=Decimal("0.2"), unbought=Decimal("0.05"))
        assert allocation_state(given) == plain
        assert allocation_state(given, version=1) == plain
        assert overall_size(1) == OVERALL_SIZE == 10 == len(plain.overall)

    def test_version_two_adds_the_account(self) -> None:
        given = inputs(equity=Decimal("5000000"), held_cash=Decimal("0.2"), unbought=Decimal("0.05"))
        state = allocation_state(given, version=2)
        assert len(state.overall) == overall_size(2) == 16
        assert state.overall[:10] == allocation_state(given).overall
        assert state.portfolios == allocation_state(given).portfolios
        assert state.overall[10:] == pytest.approx((math.log(0.05), 0.0, 0.2, 0.0, 0.05, 0.0))
        # 1억 원이 0이다.
        hundred = inputs(equity=Decimal("100000000"), held_cash=Decimal("0"), unbought=Decimal("0"))
        assert overall_numbers(hundred, version=2)[10:] == (0.0, 0.0, 0.0, 0.0, 0.0, 0.0)

    def test_version_two_marks_what_is_unknown(self) -> None:
        state = allocation_state(inputs(), version=2)
        assert state.overall[10:] == (0.0, 1.0, 0.0, 1.0, 0.0, 1.0)
        some = allocation_state(inputs(held_cash=Decimal("0.3")), version=2)
        assert some.overall[10:] == (0.0, 1.0, 0.3, 0.0, 0.0, 1.0)

    def test_rejects(self) -> None:
        with pytest.raises(ValueError):
            allocation_state(inputs(), version=3)
        with pytest.raises(TypeError):
            overall_size("2")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            inputs(equity=Decimal(0))
        with pytest.raises(ValueError):
            inputs(held_cash=Decimal("1.2"))
        with pytest.raises(ValueError):
            inputs(unbought=Decimal("-0.1"))
        with pytest.raises(TypeError):
            inputs(equity=1.5)


class TestGroups:
    """그룹의 어드밴티지와 설정 값.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    @staticmethod
    def _sample() -> PolicySample:
        given = inputs()
        return PolicySample(
            inputs=given,
            decision=AllocationDecision.from_shares({"a": 0.3, "b": 0.3, "c": 0.3}),
            names=("a", "b", "c"),
            logits=(0.0, 0.0, 0.0, 0.0),
            choices=(),
            chooses_settings=False,
            log_prob=0.0,
        )

    def test_advantages_include_the_rules(self) -> None:
        sample = self._sample()
        group = GroupOutcome(samples=(sample, sample), rewards=(1.0, 3.0), rule_rewards=(2.0, 2.0))
        # 평균 2, 모표준편차 √(2/4).
        spread = math.sqrt(0.5)
        assert group.advantages() == pytest.approx((-1 / spread, 1 / spread))
        same = GroupOutcome(samples=(sample,), rewards=(2.0,), rule_rewards=(2.0, 2.0))
        assert same.advantages() == (0.0,)
        # 규칙이 모두 높으면 정책의 것은 모두 음수다.
        low = GroupOutcome(samples=(sample, sample), rewards=(1.0, 1.5), rule_rewards=(3.0, 3.0))
        assert all(value < 0 for value in low.advantages())

    def test_each_mode_by_hand(self) -> None:
        sample = self._sample()
        group = GroupOutcome(samples=(sample, sample), rewards=(1.0, 3.0), rule_rewards=(2.0, 2.0))
        # B0: 평균 2, 모표준편차 √(2/4). 기본 방식이다.
        spread = math.sqrt(0.5)
        assert group.advantages(AdvantageMode.GROUP_STD) == pytest.approx((-1 / spread, 1 / spread))
        assert group.advantages() == group.advantages("group_std")
        # B1: 평균만 뺀다.
        assert group.advantages("group_mean") == pytest.approx((-1.0, 1.0))
        # B2: 1 − (3 + 2 + 2) ÷ 3, 3 − (1 + 2 + 2) ÷ 3.
        assert group.advantages("leave_one_out") == pytest.approx((-4 / 3, 4 / 3))
        # 보상이 모두 같으면 셋 다 0이다.
        same = GroupOutcome(samples=(sample,), rewards=(2.0,), rule_rewards=(2.0, 2.0))
        for mode in AdvantageMode:
            assert same.advantages(mode) == pytest.approx((0.0,))
        # 규칙이 없고 하나뿐이면 자기를 뺀 나머지가 없어 0이다.
        alone = GroupOutcome(samples=(sample,), rewards=(5.0,), rule_rewards=())
        assert alone.advantages("leave_one_out") == (0.0,)
        with pytest.raises(ValueError):
            group.advantages("median")

    def test_the_same_value_taken_from_everyone_changes_nothing(self) -> None:
        sample = self._sample()
        rewards, rules = (0.004, -0.002, 0.001), (0.0005, 0.003)
        group = GroupOutcome(samples=(sample,) * 3, rewards=rewards, rule_rewards=rules)
        for shift in (0.01, -0.37, 12.5):
            moved = GroupOutcome(
                samples=(sample,) * 3,
                rewards=tuple(value - shift for value in rewards),
                rule_rewards=tuple(value - shift for value in rules),
            )
            for mode in AdvantageMode:
                assert moved.advantages(mode) == pytest.approx(group.advantages(mode), abs=1e-9)
        # B2는 B1의 (G + 2) ÷ (G + 1)배다.
        assert group.advantages("leave_one_out") == pytest.approx(
            tuple(value * 5 / 4 for value in group.advantages("group_mean"))
        )

    def test_settings_defaults_and_modes(self) -> None:
        settings = GrpoSettings()
        assert settings.advantage is AdvantageMode.GROUP_STD and settings.state_version == 1
        assert GrpoSettings(advantage="leave_one_out").advantage is AdvantageMode.LEAVE_ONE_OUT
        assert GrpoSettings(advantage="group_std") == settings
        with pytest.raises(ValueError):
            GrpoSettings(advantage="median")
        with pytest.raises(TypeError):
            GrpoSettings(advantage=1)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            GrpoSettings(state_version=3)
        with pytest.raises(TypeError):
            GrpoSettings(state_version=True)

    def test_rejects(self) -> None:
        sample = self._sample()
        with pytest.raises(ValueError):
            GroupOutcome(samples=(sample,), rewards=(1.0, 2.0), rule_rewards=())
        with pytest.raises(ValueError):
            GroupOutcome(samples=(sample,), rewards=(math.nan,), rule_rewards=())
        with pytest.raises(TypeError):
            GroupOutcome(samples=(), rewards=(), rule_rewards=())
        with pytest.raises(ValueError):
            GrpoSettings(clip=1.5)
        with pytest.raises(ValueError):
            GrpoSettings(group_size=1)
        with pytest.raises(TypeError):
            GrpoSettings(choose_settings=1)  # type: ignore[arg-type]


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_cases_with_torch_pass_in_a_new_process() -> None:
    """XGBoost가 계산한 프로세스에 PyTorch를 가져오면 프로그램이 죽으므로 나눠 돌린다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    cases = Path(__file__).with_name("allocation_policy_cases.py")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        capture_output=True,
        text=True,
        cwd=Path(__file__).parents[4],
    )
    assert run.returncode == 0, run.stdout + run.stderr
