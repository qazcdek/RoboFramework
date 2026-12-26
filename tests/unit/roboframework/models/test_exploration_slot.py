"""3층의 탐색 자리(Portfolio.md 12.8, 13.9): 줄, 들어온 날, 60일의 몫, 252일의 판단, 내보낼 것.

@doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
"""

import math
import random
from datetime import date, timedelta
from decimal import Decimal

import pytest

from roboframework.models import (
    AllocationInputs,
    EqualWeightRule,
    ExplorationSlotRule,
    MarketState,
    PortfolioInput,
    TrialPortfolio,
    TradeCosts,
    WaitingCandidate,
    days_entered,
    judge,
    least_allocated,
    next_entry,
)

DAYS = [date(2027, 1, 4) + timedelta(days=offset) for offset in range(400)]


class TestQueue:
    """합격한 날의 차례, 시험 중이면 아무도, 상관 0.9 이상은 지움.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    def test_order_and_removal(self) -> None:
        queue = [
            WaitingCandidate(name="later", passed_on=date(2027, 3, 1), correlation=0.1),
            WaitingCandidate(name="similar", passed_on=date(2027, 1, 1), correlation=0.95),
            WaitingCandidate(name="b", passed_on=date(2027, 2, 1), correlation=0.89),
            WaitingCandidate(name="a", passed_on=date(2027, 2, 1), correlation=-0.2),
        ]
        entry = next_entry(queue, testing=False)
        assert entry.entering is not None and entry.entering.name == "a"
        assert [item.name for item in entry.removed] == ["similar"]
        assert next_entry(queue, testing=True).entering is None
        assert next_entry([queue[1]], testing=False).entering is None

    @pytest.mark.parametrize("correlation", [None, math.nan, math.inf])
    def test_unmeasured_correlation_stops(self, correlation: float | None) -> None:
        queue = [
            WaitingCandidate(name="first", passed_on=date(2027, 1, 1), correlation=correlation),
            WaitingCandidate(name="second", passed_on=date(2027, 2, 1), correlation=0.1),
        ]
        with pytest.raises(ValueError, match="first"):
            next_entry(queue, testing=False)
        # 차례가 오기 전의 후보는 아직 재지 않아도 된다.
        later_unmeasured = [queue[1], WaitingCandidate(name="z", passed_on=date(2027, 3, 1))]
        assert next_entry(later_unmeasured, testing=False).entering == queue[1]
        # 시험 중이면 줄을 보지 않는다.
        assert next_entry(queue, testing=True).entering is None


class TestShare:
    """들어온 날부터의 거래일 수와, 규칙 뒤의 15~25% 자름.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    def _inputs(self) -> AllocationInputs:
        portfolios = {
            name: PortfolioInput(report=None, weight=Decimal("0.25"), settings={})
            for name in ("one", "two", "three", "new")
        }
        return AllocationInputs(
            portfolios=portfolios,
            cash=Decimal(0),
            market=MarketState(),
            risk_free=0.0,
            costs=TradeCosts(buy=0.0, sell=0.0),
        )

    def test_days(self) -> None:
        assert days_entered(DAYS, DAYS[3], DAYS[3]) == 0
        assert days_entered(DAYS, DAYS[3], DAYS[70]) == 67
        with pytest.raises(ValueError):
            days_entered(DAYS, DAYS[5], DAYS[2])
        with pytest.raises(ValueError):
            days_entered(DAYS, date(2020, 1, 1), DAYS[2])

    def test_rule_limits_the_new_one(self) -> None:
        inner = EqualWeightRule(cash_share=Decimal("0.6"))
        today = [DAYS[10]]
        rule = ExplorationSlotRule(inner, TrialPortfolio(name="new", entered_on=DAYS[0]), DAYS, lambda: today[0])
        assert rule.name == inner.name
        early = rule.decide(self._inputs())
        assert early.weights["new"] == Decimal("0.15")
        assert sum(early.weights.values(), early.cash) == 1
        today[0] = DAYS[60]
        late = rule.decide(self._inputs())
        assert late.weights["new"] == Decimal("0.1")

    def test_no_candidate_is_the_same(self) -> None:
        inner = EqualWeightRule()
        rule = ExplorationSlotRule(inner, None, DAYS, lambda: DAYS[0])
        assert rule.decide(self._inputs()) == inner.decide(self._inputs())


class TestLeaver:
    """최근 126일에 가장 적게 맡긴 것. 있던 날만의 평균, 없던 것은 뺀 쪽 계좌, 같으면 먼저 들어온 것.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    def test_rules(self) -> None:
        d = Decimal
        shares = {
            "old": [d("0.3")] * 126,
            "young": [None] * 100 + [d("0.2")] * 26,
            "tie": [d("0.2")] * 126,
            "absent": [None] * 126,
        }
        order = ["old", "tie", "young", "absent"]
        assert least_allocated(shares, order, {"absent": [d("0.25")] * 126}) == "tie"
        assert least_allocated(shares, order, {"absent": [d("0.1")] * 126}) == "absent"
        # 마지막 126일만 본다.
        assert least_allocated({"x": [d(0)] * 10 + [d("0.5")] * 126, "y": [d("0.4")] * 136}, ["x", "y"]) == "y"
        with pytest.raises(ValueError):
            least_allocated(shares, order)


class TestJudge:
    """252일의 t값(Newey-West 지연 5)이 −1보다 작으면 뺀다. 날이 모자라면 아직.

    @doc: knowledge/semantic/design/Portfolio.md#139-탐색-자리의-3층-몫
    """

    def test_waits(self) -> None:
        assert judge([0.001] * 251) is None

    def test_matches_hand_formula(self) -> None:
        rng = random.Random(3)
        values = [rng.gauss(-0.0003, 0.004) for _ in range(300)]
        result = judge(values)
        assert result is not None and result.days == 252
        used = values[:252]
        mean = sum(used) / 252
        c = [v - mean for v in used]
        s = sum(x * x for x in c) / 252
        for lag in range(1, 6):
            s += 2 * (1 - lag / 6) * sum(c[i] * c[i - lag] for i in range(lag, 252)) / 252
        assert result.t == pytest.approx(mean / math.sqrt(s / 252))
        assert result.keep == (result.t >= -1)

    def test_drop_and_keep(self) -> None:
        rng = random.Random(1)
        bad = [rng.gauss(-0.002, 0.004) for _ in range(252)]
        good = [rng.gauss(0.0, 0.004) + 0.0005 for _ in range(252)]
        assert judge(bad) is not None and not judge(bad).keep  # type: ignore[union-attr]
        assert judge(good) is not None and judge(good).keep  # type: ignore[union-attr]
        assert not judge([-0.001] * 252).keep  # type: ignore[union-attr]
        assert judge([0.0] * 252).keep  # type: ignore[union-attr]
        with pytest.raises(ValueError):
            judge([math.nan] * 252)
