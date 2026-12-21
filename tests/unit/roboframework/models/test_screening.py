"""알파 검사(쌍 만들기와 다섯 검사) 테스트.

@doc: knowledge/semantic/design/Models.md#138-검사의-공개-인터페이스
"""

import math
import random
from datetime import date, timedelta

import pytest

from roboframework.features import PairForm
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import (
    Screening,
    daily_mean,
    explore_candidates,
    required_z,
    screen_alphas,
)

STOCKS = [
    Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
    for number in range(30)
]
H = 5


def _world(days: int = 160, seed: int = 1) -> tuple[dict, dict]:
    """good은 정답을 가리키고, copy는 good과 같고, noise는 아무것도 아니며, sticky는 날마다 같은 값이다.

    정답은 H일 동안의 일수익률을 더한 것이라 이웃한 날끼리 겹친다.
    """
    rng = random.Random(seed)
    sticky = {stock: rng.gauss(0, 1) for stock in STOCKS}
    daily = [{stock: rng.gauss(0, 1) for stock in STOCKS} for _ in range(days + H)]
    features, returns = {}, {}
    for t in range(days):
        day = date(2021, 1, 1) + timedelta(days=t)
        features[day], returns[day] = {}, {}
        for stock in STOCKS:
            good = rng.gauss(0, 1)
            features[day][stock] = {
                "good": good,
                "copy": good,
                "noise": rng.gauss(0, 1),
                "sticky": sticky[stock],
                "base_a": rng.gauss(0, 1),
                "volatility_60d": abs(rng.gauss(0.02, 0.01)) + 0.001,
            }
            future = math.fsum(daily[t + k][stock] for k in range(1, H + 1))
            returns[day][stock] = 0.6 * good + future
    return features, returns


@pytest.fixture(scope="module")
def result() -> Screening:
    """작은 가짜 세계의 검사 결과.

    @doc: knowledge/semantic/design/Models.md#138-검사의-공개-인터페이스
    """
    features, returns = _world()
    return screen_alphas(
        features, returns, alphas=["good", "noise", "sticky", "copy"], base=["base_a"],
        volatility="volatility_60d", answer_days=H, fake_alphas=12, fake_answers=4,
    )


def _candidate(result: Screening, name: str):  # type: ignore[no-untyped-def]
    return next(item for item in result.candidates if item.name == name)


def _comparison(result: Screening, one: str, other: str):  # type: ignore[no-untyped-def]
    return next(
        item for item in result.comparisons
        if {item.first, item.second} == {one, other}
    )


class TestDailyMean:
    """daily_mean: 자기상관만큼 깎은 t값.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    """

    def test_lag_zero_is_plain_t(self) -> None:
        values = [0.1, -0.2, 0.3, 0.05, 0.0, 0.2]
        mean = sum(values) / len(values)
        spread = math.sqrt(sum((v - mean) ** 2 for v in values) / len(values))
        result = daily_mean(values, 0)
        assert result.t == pytest.approx(mean / (spread / math.sqrt(len(values))))
        assert result.effective_count == pytest.approx(len(values))

    def test_overlap_shrinks_t(self) -> None:
        rng = random.Random(2)
        noise = [rng.gauss(0.05, 1) for _ in range(400)]
        overlapping = [sum(noise[t : t + 10]) / 10 for t in range(390)]
        plain = daily_mean(overlapping, 0)
        adjusted = daily_mean(overlapping, 20)
        assert abs(adjusted.t) < abs(plain.t)
        assert adjusted.effective_count < 390 / 3

    def test_empty(self) -> None:
        assert daily_mean([], 5).t == 0.0


class TestRequiredZ:
    """required_z: 시험한 수에 따른 기준.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    """

    def test_values(self) -> None:
        assert required_z(1) == pytest.approx(1.95996, abs=1e-4)
        assert required_z(100) == pytest.approx(3.4808, abs=1e-3)
        with pytest.raises(ValueError):
            required_z(0)
        with pytest.raises(TypeError):
            required_z(True)


class TestScreening:
    """screen_alphas: 후보와 다섯 검사.

    @doc: knowledge/semantic/design/Models.md#132-검사-항목
    """

    def test_candidates_include_pairs(self, result: Screening) -> None:
        names = {item.name for item in result.candidates}
        assert {"good", "noise", "sticky", "copy", "base_a"} <= names
        assert len(names) == 5 + 10 * 3
        pair = _candidate(result, "pair_prediction_gap_good_vs_noise")
        assert pair.pair is not None and pair.pair.form is PairForm.PREDICTION_GAP
        assert pair.in_parents and pair.adjusted_power is None
        assert result.day_count == 160

    def test_power(self, result: Screening) -> None:
        good = _candidate(result, "good")
        assert good.power.mean > 0.2
        assert good.passes(300)
        assert abs(_candidate(result, "noise").power.mean) < 0.05

    def test_base_has_no_adjusted_power_and_alphas_do(self, result: Screening) -> None:
        assert _candidate(result, "base_a").is_base
        assert _candidate(result, "base_a").adjusted_power is None
        adjusted = _candidate(result, "good").adjusted_power
        assert adjusted is not None and adjusted.mean > 0.2

    def test_persistent_alpha_gets_a_wider_null(self, result: Screening) -> None:
        sticky, noise = _candidate(result, "sticky"), _candidate(result, "noise")
        assert sticky.persistence > 0.95
        assert abs(noise.persistence) < 0.2
        assert sticky.null_scale > noise.null_scale
        assert sticky.required_t(10) == pytest.approx(sticky.null_scale * required_z(10))

    def test_comparisons(self, result: Screening) -> None:
        same = _comparison(result, "good", "copy")
        assert same.is_same and same.overlaps
        assert same.power_correlation == pytest.approx(1.0)
        assert same.twisted is not None
        other = _comparison(result, "good", "noise")
        assert not other.overlaps
        assert other.twisted is not None and other.twisted.difference.day_count > 0
        assert _comparison(result, "pair_target_distance_good_vs_noise", "good").twisted is None

    def test_line(self, result: Screening) -> None:
        line = _candidate(result, "pair_target_distance_good_vs_noise").pair
        assert line is not None
        assert line.first == "good" and line.second == "noise"
        assert line.first_slope.t > 1
        assert line.is_unstable == (abs(line.second_slope.t) < 1)

    def test_same_seed_same_result(self) -> None:
        features, returns = _world(days=80, seed=4)
        arguments = dict(
            alphas=["good", "noise"], base=["base_a"], volatility="volatility_60d",
            answer_days=H, fake_alphas=3, fake_answers=2, make_pairs=False,
        )
        assert screen_alphas(features, returns, **arguments) == screen_alphas(
            features, returns, **arguments
        )

    def test_rows_without_values_are_dropped(self) -> None:
        features, returns = _world(days=80, seed=5)
        first = min(features)
        features[first][STOCKS[0]] = {**features[first][STOCKS[0]], "noise": None}
        result = screen_alphas(
            features, returns, alphas=["noise"], base=[], volatility="volatility_60d",
            answer_days=H, fake_alphas=2, fake_answers=2, make_pairs=False,
        )
        assert result.day_count == 80

    def test_rejects(self) -> None:
        features, returns = _world(days=12, seed=6)
        with pytest.raises(ValueError, match="need at least"):
            screen_alphas(features, returns, alphas=["good"], base=[],
                          volatility="volatility_60d", answer_days=H)
        with pytest.raises(ValueError):
            screen_alphas(features, returns, alphas=[], base=[],
                          volatility="volatility_60d", answer_days=H)
        with pytest.raises(TypeError):
            screen_alphas(features, returns, alphas=["good"], base=[],
                          volatility="volatility_60d", answer_days=1.5)  # type: ignore[arg-type]


def _fake_screening(ts: list[float], base: int = 0) -> Screening:
    """t값만 정한 후보들. 앞의 base개는 기본 지표다."""
    from roboframework.models import CandidateResult, DailyMean

    candidates = tuple(
        CandidateResult(
            name=f"alpha_{number}",
            is_base=number < base,
            pair=None,
            power=DailyMean(mean=0.0, t=t, day_count=100, effective_count=100.0),
            null_scale=1.0,
            persistence=0.0,
            adjusted_power=None,
        )
        for number, t in enumerate(ts)
    )
    return Screening(
        first_day=date(2021, 1, 1), last_day=date(2021, 6, 1), day_count=100, answer_days=5,
        candidates=candidates, comparisons=(),
    )


class TestExploreCandidates:
    """explore_candidates: 문턱을 넘지 못한 후보를 낮은 확률로 고른다.

    @doc: knowledge/semantic/design/Models.md#139-탐색
    """

    def test_same_seed_same_result(self) -> None:
        screening = _fake_screening([0.5] * 200)
        first = explore_candidates(screening, 10, rate=0.3, seed=7)
        assert first == explore_candidates(screening, 10, rate=0.3, seed=7)
        assert first != explore_candidates(screening, 10, rate=0.3, seed=8)

    def test_rate_zero_and_one(self) -> None:
        screening = _fake_screening([0.5, 10.0, -0.3, 1.0], base=0)
        assert explore_candidates(screening, 10, rate=0.0, seed=1) == ()
        assert explore_candidates(screening, 10, rate=1.0, seed=1) == (
            "alpha_0", "alpha_2", "alpha_3"
        )

    def test_passing_and_base_are_never_chosen(self) -> None:
        screening = _fake_screening([0.1, 0.2, 9.0, -9.0, 0.3], base=2)
        chosen = explore_candidates(screening, 1, rate=1.0, seed=3)
        assert chosen == ("alpha_4",)
        # 문턱은 M으로 본다. M이 크면 t값 3도 넘지 못한다.
        borderline = _fake_screening([3.0])
        assert explore_candidates(borderline, 1, rate=1.0, seed=0) == ()
        assert explore_candidates(borderline, 300, rate=1.0, seed=0) == ("alpha_0",)

    def test_share_is_near_the_rate(self) -> None:
        screening = _fake_screening([0.5] * 4000)
        chosen = explore_candidates(screening, 10, seed=11)
        assert 0.04 < len(chosen) / 4000 < 0.06

    def test_rejects(self) -> None:
        screening = _fake_screening([0.5])
        with pytest.raises(ValueError):
            explore_candidates(screening, 10, rate=1.5, seed=0)
        with pytest.raises(TypeError):
            explore_candidates(screening, 10, rate=0.1, seed=True)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            explore_candidates(screening, 0, seed=0)
        with pytest.raises(TypeError):
            explore_candidates("screening", 10, seed=0)  # type: ignore[arg-type]
