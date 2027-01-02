"""전략 D(최소분산)의 계산과 전략 테스트.

@doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
"""

import itertools
import math
import random
import time
from datetime import datetime
from decimal import Decimal

import pytest

from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    RETURN_PATH_FEATURE,
    DecisionReason,
    Forecast,
    HeldWeights,
    MinimumVarianceStrategy,
    Observation,
    PortfolioInputs,
    Prediction,
    TradeCosts,
)
from roboframework.models import min_variance as mv
from roboframework.models.min_variance import (
    SolverError,
    box_minimum_variance,
    floor_cap_minimum_variance,
    has_long_gap,
    shrunk_covariance,
    variance,
)

DAYS = 252


def _market(count: int, days: int, seed: int, *, factors: int = 1) -> list[list[float]]:
    """요인 몇 개와 종목마다의 잡음으로 만든 일수익률(종목 × 날)."""
    rng = random.Random(seed)
    paths = [[rng.gauss(0, 0.01) for _ in range(days)] for _ in range(factors)]
    rows = []
    for _ in range(count):
        loads = [rng.uniform(-0.5, 1.5) for _ in range(factors)]
        noise = rng.uniform(0.003, 0.03)
        rows.append(
            [
                sum(load * path[day] for load, path in zip(loads, paths, strict=True)) + rng.gauss(0, noise)
                for day in range(days)
            ]
        )
    return rows


def _loop_shrinkage(returns: list[list[float]]) -> tuple[list[list[float]], float]:
    """Ledoit·Wolf(2004) 부록 B를 그대로 옮긴 느린 셈(견줄 답)."""
    count, days = len(returns), len(returns[0])
    x = [[value - math.fsum(row) / days for value in row] for row in returns]
    s = [[math.fsum(a * b for a, b in zip(x[i], x[j], strict=True)) / days for j in range(count)] for i in range(count)]
    r = [[s[i][j] / math.sqrt(s[i][i] * s[j][j]) for j in range(count)] for i in range(count)]
    average = math.fsum(r[i][j] for i in range(count) for j in range(count) if i != j) / (count * (count - 1))
    f = [[s[i][i] if i == j else average * math.sqrt(s[i][i] * s[j][j]) for j in range(count)] for i in range(count)]
    pi_hat = [
        [math.fsum((x[i][t] * x[j][t] - s[i][j]) ** 2 for t in range(days)) / days for j in range(count)]
        for i in range(count)
    ]

    def theta(k: int, i: int, j: int) -> float:
        return math.fsum((x[k][t] ** 2 - s[k][k]) * (x[i][t] * x[j][t] - s[i][j]) for t in range(days)) / days

    rho = math.fsum(pi_hat[i][i] for i in range(count)) + math.fsum(
        average / 2 * (math.sqrt(s[j][j] / s[i][i]) * theta(i, i, j) + math.sqrt(s[i][i] / s[j][j]) * theta(j, i, j))
        for i in range(count)
        for j in range(count)
        if i != j
    )
    gamma = math.fsum((f[i][j] - s[i][j]) ** 2 for i in range(count) for j in range(count))
    pi = math.fsum(map(math.fsum, pi_hat))
    delta = max(0.0, min((pi - rho) / gamma / days, 1.0))
    return [[delta * f[i][j] + (1 - delta) * s[i][j] for j in range(count)] for i in range(count)], delta


class TestShrunkCovariance:
    """Ledoit·Wolf 축소 공분산: 느린 셈과 같음, 나쁜 입력.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """

    @pytest.mark.parametrize("seed", range(3))
    def test_matches_loop(self, seed: int) -> None:
        returns = _market(6, 40, seed, factors=2)
        expected, delta = _loop_shrinkage(returns)
        result = shrunk_covariance(returns)
        assert result.intensity == pytest.approx(delta, rel=1e-9, abs=1e-12)
        for row, want in zip(result.matrix.tolist(), expected, strict=True):
            assert row == pytest.approx(want, rel=1e-9, abs=1e-15)
        assert not result.matrix.flags.writeable

    def test_identical_stocks_still_solvable(self) -> None:
        returns = _market(4, 60, 1)
        returns.append(list(returns[0]))
        result = shrunk_covariance(returns)
        assert 0 < result.intensity <= 1
        weights = box_minimum_variance(result.matrix, 0.0, 1.0)
        assert sum(weights) == pytest.approx(1)

    def test_bad_inputs(self) -> None:
        with pytest.raises(ValueError, match="two stocks"):
            shrunk_covariance([[0.01, 0.02]])
        with pytest.raises(ValueError, match="same number"):
            shrunk_covariance([[0.01, 0.02], [0.01]])
        with pytest.raises(ValueError, match="finite"):
            shrunk_covariance([[0.01, math.nan], [0.01, 0.02]])
        with pytest.raises(ValueError, match="zero variance"):
            shrunk_covariance([[0.01, 0.01, 0.01], [0.01, 0.02, 0.0]])


def _kkt_ok(matrix: list[list[float]], weights: list[float], low: float, high: float) -> bool:
    """합 1, 범위, 그리고 풀린 종목의 기울기가 같고 묶인 종목의 기울기가 맞는 쪽인지."""
    gradient = [2 * math.fsum(a * b for a, b in zip(row, weights, strict=True)) for row in matrix]
    free = [g for g, w in zip(gradient, weights, strict=True) if low + 1e-9 < w < high - 1e-9]
    if not free:
        return True
    level = sum(free) / len(free)
    tolerance = 1e-7 * max(map(abs, gradient))
    for g, w in zip(gradient, weights, strict=True):
        if w <= low + 1e-9 and g < level - tolerance:
            return False
        if w >= high - 1e-9 and g > level + tolerance:
            return False
        if low + 1e-9 < w < high - 1e-9 and abs(g - level) > tolerance:
            return False
    return abs(sum(weights) - 1) < 1e-9 and all(low - 1e-12 <= w <= high + 1e-12 for w in weights)


class TestBoxSolver:
    """합이 1이고 범위가 있는 최소분산: 최적 조건, 풀 수 없음, 큰 문제(손 소거와 역행렬 고침).

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """

    @pytest.mark.parametrize(("count", "low", "high"), [(5, 0.0, 1.0), (8, 0.05, 0.3), (12, 0.0, 0.15), (90, 0.0, 0.25)])
    def test_optimality(self, count: int, low: float, high: float) -> None:
        matrix = shrunk_covariance(_market(count, DAYS, count, factors=3)).matrix.tolist()
        weights = box_minimum_variance(matrix, low, high)
        assert _kkt_ok(matrix, weights, low, high)

    def test_independent_many_free(self) -> None:
        # 서로 거의 독립인 200종목이면 대부분이 풀린다(64보다 큰 역행렬을 손으로 셈한다).
        rng = random.Random(3)
        returns = [[rng.gauss(0, 0.02) for _ in range(DAYS)] for _ in range(200)]
        matrix = shrunk_covariance(returns).matrix.tolist()
        weights = box_minimum_variance(matrix, 0.0, 0.25)
        assert sum(w > 1e-9 for w in weights) > 64
        assert _kkt_ok(matrix, weights, 0.0, 0.25)

    def test_integer_bounds(self) -> None:
        # 하한과 상한을 정수로 주어도 비중이 정수로 잘리지 않는다.
        matrix = shrunk_covariance(_market(6, DAYS, 9, factors=2)).matrix.tolist()
        assert box_minimum_variance(matrix, 0, 1) == pytest.approx(box_minimum_variance(matrix, 0.0, 1.0))
        weights = box_minimum_variance(matrix, 0, 1)
        assert sum(weights) == pytest.approx(1)
        assert _kkt_ok(matrix, weights, 0.0, 1.0)

    def test_only_equal_weights_fit(self) -> None:
        matrix = shrunk_covariance(_market(4, 30, 2)).matrix
        assert box_minimum_variance(matrix, 0.25, 0.5) == [0.25] * 4
        assert box_minimum_variance(matrix, 0.0, 0.25) == [0.25] * 4

    def test_infeasible(self) -> None:
        matrix = shrunk_covariance(_market(3, 30, 2)).matrix
        with pytest.raises(ValueError, match="sum to 1"):
            box_minimum_variance(matrix, 0.0, 0.3)
        with pytest.raises(ValueError, match="sum to 1"):
            box_minimum_variance(matrix, 0.4, 0.5)

    def test_singular_part_fails(self) -> None:
        # 풀린 종목의 부분 행렬이 특이하면 SolverError다(작은 것은 LAPACK, 큰 것은 손 소거).
        import numpy as np

        for size in (3, 70):
            matrix = np.eye(size)
            matrix[0, 1] = matrix[1, 0] = 1.0
            with pytest.raises(SolverError):
                mv._inverse_positive(matrix)


def _brute(matrix: list[list[float]], floor: float, cap: float) -> float:
    best = math.inf
    count = len(matrix)
    for size in range(math.ceil(1 / cap - 1e-12), math.floor(1 / floor + 1e-12) + 1):
        for subset in itertools.combinations(range(count), size):
            part = [[matrix[i][j] for j in subset] for i in subset]
            best = min(best, variance(part, box_minimum_variance(part, floor, cap)))
    return best


def _value(matrix: list[list[float]], names: list[str], weights: dict[str, float]) -> float:
    chosen = [names.index(name) for name in weights]
    return variance([[matrix[i][j] for j in chosen] for i in chosen], [weights[names[i]] for i in chosen])


class TestFloorCap:
    """하한과 상한: 모두 세어 본 답과의 차이, 같은 답, 이름 순서의 동점, 나쁜 값.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """

    @pytest.mark.parametrize("seed", range(4))
    def test_near_brute_force(self, seed: int) -> None:
        names = [f"{number:02d}" for number in range(10)]
        matrix = shrunk_covariance(_market(10, DAYS, 40 + seed, factors=1 + seed % 3)).matrix.tolist()
        weights = floor_cap_minimum_variance(matrix, names, floor=0.105, cap=0.25)
        assert all(0.105 - 1e-9 <= w <= 0.25 + 1e-9 for w in weights.values())
        assert sum(weights.values()) == pytest.approx(1, abs=1e-8)
        # 13.7: 낸 비중은 9자리로 반올림하므로 그만큼의 차이는 있다.
        assert _value(matrix, names, weights) <= _brute(matrix, 0.105, 0.25) * (1 + 1e-6)

    def test_same_answer_in_any_order(self) -> None:
        returns = _market(30, DAYS, 7, factors=2)
        names = [f"S{number:02d}" for number in range(30)]
        first = floor_cap_minimum_variance(shrunk_covariance(returns).matrix, names, floor=0.105, cap=0.25)
        order = list(reversed(range(30)))
        second = floor_cap_minimum_variance(
            shrunk_covariance([returns[k] for k in order]).matrix,
            [names[k] for k in order],
            floor=0.105,
            cap=0.25,
        )
        assert first == second

    def test_identical_stocks_break_by_name(self) -> None:
        # 같은 수익률의 두 종목은 공분산에서 서로 바꿔도 같으므로 답도 이름만 바뀐 것이 아니라 이름 순서로 정해진다.
        returns = _market(8, DAYS, 11)
        twins = [*returns, list(returns[0])]
        names = ["B", "C", "D", "E", "F", "G", "H", "I", "A"]
        weights = floor_cap_minimum_variance(shrunk_covariance(twins).matrix, names, floor=0.105, cap=0.25)
        swapped = floor_cap_minimum_variance(
            shrunk_covariance(twins).matrix, ["A", *names[1:-1], "B"], floor=0.105, cap=0.25
        )
        assert weights == swapped

    def test_bad_values(self) -> None:
        matrix = shrunk_covariance(_market(5, 30, 1)).matrix
        names = list("ABCDE")
        with pytest.raises(ValueError, match="at least 4"):
            floor_cap_minimum_variance(matrix[:3, :3], names[:3], floor=0.105, cap=0.25)
        with pytest.raises(ValueError, match="no number"):
            floor_cap_minimum_variance(matrix, names, floor=0.3, cap=0.32)
        with pytest.raises(ValueError, match="different name"):
            floor_cap_minimum_variance(matrix, list("AABCD"), floor=0.105, cap=0.25)
        with pytest.raises(ValueError, match="0 < floor"):
            floor_cap_minimum_variance(matrix, names, floor=0.3, cap=0.2)

    def test_two_hundred_stocks_in_time(self) -> None:
        # 13.7: 종목 200, 하루. 고르는 날 한 번에 1초 안이 목표다(기계가 바쁠 때를 보아 3초로 잰다).
        returns = _market(200, DAYS, 5, factors=3)
        names = [f"{number:06d}" for number in range(200)]
        start = time.perf_counter()
        weights = floor_cap_minimum_variance(shrunk_covariance(returns).matrix, names, floor=0.105, cap=0.25)
        assert time.perf_counter() - start < 3
        assert 4 <= len(weights) <= 9


def _stock(name: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=name, asset_class=AssetClass.STOCK)


def _inputs(
    as_of: datetime,
    paths: dict[str, list[float]],
    held: dict[str, str] | None = None,
    *,
    forecast: bool = False,
) -> PortfolioInputs:
    weights = {_stock(name): Decimal(value) for name, value in (held or {}).items()}
    observation = Observation(
        as_of=as_of, features={_stock(name): {RETURN_PATH_FEATURE: path} for name, path in paths.items()}
    )
    prediction = None
    if forecast:
        prediction = Forecast(
            as_of=as_of,
            prediction_name="risk_premium_20d",
            predictions={_stock(name): Prediction(value=0.0, confidence=0.5) for name in paths},
        )
    return PortfolioInputs(
        observation=observation,
        forecast=prediction,
        is_calibrated=True,
        holdings=HeldWeights(weights=weights, cash=1 - sum(weights.values(), Decimal(0))),
        costs=TradeCosts(buy=0.00015, sell=0.00215),
        horizon_days=20,
        moving={},
        smallest_steps={},
    )


def _paths(count: int, seed: int) -> dict[str, list[float]]:
    return {f"S{number:03d}": row for number, row in enumerate(_market(count, DAYS, seed, factors=2))}


class TestMinimumVarianceStrategy:
    """D 전략: 설명서, 합과 범위, 빈 값과 못 푸는 때, 고르지 않은 보유.

    @doc: knowledge/semantic/design/Portfolio.md#137-d-최소분산
    """

    def test_manifest(self) -> None:
        strategy = MinimumVarianceStrategy()
        assert strategy.manifest.name == "min-variance-floor-10_5-cap-25-kr"
        assert strategy.manifest.features == ("return_path_252d",)
        assert not strategy.uses_forecast
        assert [item.name for item in strategy.hyperparameters] == [
            "rebalance",
            "band_upper",
            "band_lower",
            "speed",
        ]
        assert MinimumVarianceStrategy(horizon_days=5).manifest.name.endswith("-5d-kr")

    def test_bad_construction(self) -> None:
        with pytest.raises(TypeError):
            MinimumVarianceStrategy(floor=0.1)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            MinimumVarianceStrategy(floor=Decimal("0.3"), cap=Decimal("0.2"))
        with pytest.raises(ValueError, match="no number"):
            MinimumVarianceStrategy(floor=Decimal("0.3"), cap=Decimal("0.32"))

    def test_weights_in_range_rest_cash(self, as_of: datetime) -> None:
        decision = MinimumVarianceStrategy().decide(_inputs(as_of, _paths(40, 3)))
        weights = decision.target.weights
        assert 4 <= len(weights) <= 9
        assert all(Decimal("0.104999") <= w <= Decimal("0.25") for w in weights.values())
        cash = decision.target.cash[Currency.KRW]
        assert cash >= 0
        assert sum(weights.values(), cash) == 1

    def test_flat_stock_skipped_and_held_unchosen_sold(self, as_of: datetime) -> None:
        paths = _paths(12, 4)
        paths["FLAT"] = [0.0] * DAYS
        decision = MinimumVarianceStrategy().decide(_inputs(as_of, paths, {"FLAT": "0.2"}))
        assert _stock("FLAT") not in decision.target.weights
        assert decision.reasons[_stock("FLAT")] is DecisionReason.SELL

    def test_long_gap_skipped(self, as_of: datetime) -> None:
        # 0이 21일 이어지면(긴 정지 뒤 움직임이 사라짐, 짧은 상장) 넣지 않고 든 것은 판다. 20일이면 넣을 수 있다.
        paths = _paths(12, 9)
        halted = list(paths["S000"])
        halted[100:121] = [0.0] * 21
        paths["HALT"] = halted
        assert has_long_gap(halted)
        short = list(paths["S001"])
        short[100:120] = [0.0] * 20
        assert not has_long_gap(short)
        assert has_long_gap([0.0] * 21 + list(paths["S002"][21:]))
        decision = MinimumVarianceStrategy().decide(_inputs(as_of, paths, {"HALT": "0.2"}))
        assert _stock("HALT") not in decision.target.weights
        assert decision.reasons[_stock("HALT")] is DecisionReason.SELL

    def test_too_few_stocks_cap_each(self, as_of: datetime) -> None:
        paths = _paths(3, 5)
        paths["FLAT"] = [0.0] * DAYS
        decision = MinimumVarianceStrategy().decide(_inputs(as_of, paths))
        assert decision.target.weights == dict.fromkeys(map(_stock, ["S000", "S001", "S002"]), Decimal("0.25"))
        assert decision.target.cash[Currency.KRW] == Decimal("0.25")

    def test_nothing_usable_is_all_cash(self, as_of: datetime) -> None:
        decision = MinimumVarianceStrategy().decide(_inputs(as_of, {"FLAT": [0.0] * DAYS}))
        assert decision.target.weights == {}
        assert decision.target.cash[Currency.KRW] == 1

    def test_solver_failure_holds(self, as_of: datetime, monkeypatch: pytest.MonkeyPatch) -> None:
        def fail(*args: object, **kwargs: object) -> None:
            raise SolverError("the covariance is singular on the chosen stocks")

        monkeypatch.setattr("roboframework.models.portfolio_candidates.floor_cap_minimum_variance", fail)
        decision = MinimumVarianceStrategy().decide(_inputs(as_of, _paths(10, 6), {"S001": "0.3"}))
        assert decision.target.weights == {_stock("S001"): Decimal("0.3")}
        assert decision.reasons[_stock("S001")] is DecisionReason.KEEP

    def test_rejects_forecast(self, as_of: datetime) -> None:
        with pytest.raises(ValueError, match="does not use"):
            MinimumVarianceStrategy().decide(_inputs(as_of, _paths(6, 7), forecast=True))

    def test_same_result_twice(self, as_of: datetime) -> None:
        inputs = _inputs(as_of, _paths(30, 8))
        strategy = MinimumVarianceStrategy()
        assert strategy.decide(inputs) == strategy.decide(inputs)

    def test_rounding_constants(self) -> None:
        # 13.7의 비교와 반올림의 값이 문서와 같다.
        assert (mv.SAME_VARIANCE, mv.WEIGHT_TOLERANCE, mv.WEIGHT_DIGITS) == (1e-9, 1e-9, 9)
