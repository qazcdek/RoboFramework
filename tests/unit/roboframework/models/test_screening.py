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
    ReferenceAlpha,
    Screening,
    daily_mean,
    explore_candidates,
    required_z,
    screen_alphas,
    weak_pool,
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


def _fake_screening(
    ts: list[float],
    base: int = 0,
    *,
    powers: list[float] | None = None,
    halves: list[tuple[float, float]] | None = None,
    comparisons: tuple = (),
) -> Screening:
    """판정의 t값(기본 지표를 뺀 예측력)만 정한 후보들. 앞의 base개는 기본 지표다.

    powers를 주면 빼기 전의 예측력 t값이고, 주지 않으면 ts와 같다.
    """
    from roboframework.models import CandidateResult, DailyMean

    def mean(t: float) -> DailyMean:
        return DailyMean(mean=0.0, t=t, day_count=100, effective_count=100.0)

    candidates = tuple(
        CandidateResult(
            name=f"alpha_{number}",
            is_base=number < base,
            pair=None,
            power=mean(powers[number] if powers else t),
            null_scale=1.0,
            persistence=0.0,
            adjusted_power=None if number < base else mean(t),
            adjusted_halves=(
                None if number < base
                else halves[number] if halves else (math.copysign(1, t), math.copysign(1, t))
            ),
        )
        for number, t in enumerate(ts)
    )
    return Screening(
        first_day=date(2021, 1, 1), last_day=date(2021, 6, 1), day_count=100, answer_days=5,
        candidates=candidates, comparisons=comparisons,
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


class TestTwoStages:
    """두 단계 판정: 강한 알파와 약한 알파 풀(I64, E730, S40).

    @doc: knowledge/semantic/design/Models.md#1312-두-단계-판정
    """

    def test_inherited_power_passes_nothing(self) -> None:
        """빼기 전의 예측력은 크지만 기본 지표를 빼면 작은 후보는 어느 단계도 통과하지 못한다."""
        screening = _fake_screening([0.3, 0.2], powers=[9.0, -8.0])
        candidate = screening.candidates[0]
        assert candidate.judged_t == 0.3
        assert not candidate.is_strong(10) and not candidate.passes(10)
        assert weak_pool(screening, 10) == ()
        assert explore_candidates(screening, 10, rate=1.0, seed=0) == ("alpha_0", "alpha_1")

    def test_base_is_judged_by_power_for_reference(self) -> None:
        screening = _fake_screening([5.0, 0.1], base=1)
        assert screening.candidates[0].judged_t == 5.0
        assert screening.candidates[0].is_strong(10)
        assert weak_pool(screening, 10) == ()

    def test_without_adjusted_power(self) -> None:
        from roboframework.models import CandidateResult, DailyMean

        candidate = CandidateResult(
            name="gap", is_base=False, pair=None,
            power=DailyMean(mean=0.0, t=9.0, day_count=10, effective_count=10.0),
            null_scale=1.0, persistence=0.0, adjusted_power=None,
        )
        assert candidate.judged_t is None and candidate.p_value is None
        assert not candidate.is_strong(1)

    def test_benjamini_hochberg(self) -> None:
        # p값: t=3 → 0.0027, t=2.5 → 0.0124, t=2 → 0.0455, t=1 → 0.317, M=10, q=0.2
        # 기준 q·k/M: 0.02, 0.04, 0.06, 0.08 → 앞의 셋이 통과한다.
        screening = _fake_screening([1.0, 2.0, 3.0, 2.5])
        assert weak_pool(screening, 10) == ("alpha_2", "alpha_3", "alpha_1")
        # M이 크면 기준이 작아져 첫째만 남는다: 0.2 × 1 ÷ 50 = 0.004.
        assert weak_pool(screening, 50) == ("alpha_2",)
        assert weak_pool(screening, 10, q=0.01) == ()
        # 강한 알파는 본페로니(M=10, 2.81)로 본다.
        assert [c.name for c in screening.candidates if c.is_strong(10)] == ["alpha_2"]

    def test_overlap_drops_the_weaker(self) -> None:
        from roboframework.models import Comparison

        comparisons = (
            Comparison(first="alpha_2", second="alpha_3", value_correlation=0.8,
                       power_correlation=None, twisted=None),
        )
        screening = _fake_screening([1.0, 2.0, 3.0, 2.5], comparisons=comparisons)
        assert weak_pool(screening, 10) == ("alpha_2", "alpha_1")
        # 이미 풀에 있는 알파와 겹쳐도 빠진다. 검사에 없는 짝은 overlaps로 준다.
        assert weak_pool(
            screening, 10, pool=["old"], overlaps={frozenset({"old", "alpha_2"}): -0.75}
        ) == ("alpha_3", "alpha_1")

    def test_direction_must_hold(self) -> None:
        screening = _fake_screening(
            [3.0, 2.5], halves=[(0.02, -0.01), (0.03, 0.01)]
        )
        assert weak_pool(screening, 10) == ("alpha_1",)
        # 풀에 들지 못한 것은 탐색할 수 있다. 강한 것은 탐색하지 않는다.
        assert explore_candidates(screening, 10, rate=1.0, seed=0) == ()
        # M이 크면 둘 다 풀에 들지 못하고 강하지도 않아 탐색할 수 있다.
        assert explore_candidates(screening, 100, rate=1.0, seed=0) == ("alpha_0", "alpha_1")

    def test_screen_gives_halves(self, result: Screening) -> None:
        good = next(item for item in result.candidates if item.name == "good")
        assert good.adjusted_halves is not None
        assert good.adjusted_halves[0] > 0 and good.adjusted_halves[1] > 0
        pool = weak_pool(result, 10)
        # good과 copy는 같은 값이라 하나만 든다.
        assert len({"good", "copy"} & set(pool)) == 1
        base = next(item for item in result.candidates if item.name == "base_a")
        assert base.adjusted_halves is None

    def test_rejects(self) -> None:
        with pytest.raises(ValueError):
            weak_pool(_fake_screening([1.0]), 10, q=0.0)
        with pytest.raises(TypeError):
            weak_pool("screening", 10)  # type: ignore[arg-type]



class TestReferences:
    """비교용 알파: 앞 검사에서 풀에 든 알파와의 겹침을 이번 검사의 날로 다시 잰다(E744, S41).

    @doc: knowledge/semantic/design/Models.md#1312-두-단계-판정
    """

    @staticmethod
    def _screen(features: dict, returns: dict, references: tuple = (), **options):  # type: ignore[no-untyped-def]
        settings = dict(
            alphas=["copy", "noise", "sticky"], base=["base_a"], volatility="volatility_60d",
            answer_days=H, make_pairs=False, fake_alphas=4, fake_answers=2,
        )
        settings.update(options)
        return screen_alphas(features, returns, references=references, **settings)

    def test_same_values_as_a_pool_alpha_stay_out(self) -> None:
        """앞 검사에서 good이 풀에 들었다. 같은 값의 copy는 이번 검사에서 풀에 들지 않는다."""
        features, returns = _world()
        alone = self._screen(features, returns)
        assert "copy" in weak_pool(alone, 10)
        screening = self._screen(
            features, returns, (ReferenceAlpha(name="good", columns=("good",)),)
        )
        (reference,) = screening.references
        assert reference.is_computed and reference.day_count == screening.day_count
        assert reference.correlations is not None
        assert reference.correlations["copy"] == pytest.approx(1.0)
        assert abs(reference.correlations["noise"]) < 0.2
        # overlaps도 pool도 주지 않아도 비교용 알파와 겹쳐 빠진다.
        assert "copy" not in weak_pool(screening, 10)

    def test_references_change_neither_candidates_nor_count(self) -> None:
        """비교용 알파는 후보가 아니다. 후보의 결과, 판정의 수 M, 탐색이 그대로다."""
        features, returns = _world()
        alone = self._screen(features, returns)
        screening = self._screen(
            features, returns,
            (ReferenceAlpha(name="far", columns=("good",)),
             ReferenceAlpha(name="other", columns=("base_a",))),
        )
        assert screening.candidates == alone.candidates
        assert screening.comparisons == alone.comparisons
        assert {item.name for item in screening.candidates}.isdisjoint({"far", "other"})
        # 겹치지 않는 후보의 판정은 같은 M으로 그대로다. 겹치는 copy만 빠진다.
        assert weak_pool(screening, 1) == tuple(
            name for name in weak_pool(alone, 1) if name != "copy"
        )
        assert explore_candidates(screening, 1, rate=1.0, seed=0, pool=()) == explore_candidates(
            alone, 1, rate=1.0, seed=0, pool=()
        )

    def test_missing_rows_are_ranked_again(self) -> None:
        """비교용 알파의 값이 없는 종목은 빼고, 남은 종목으로 다시 순위를 매긴다."""
        features, returns = _world()
        gaps = {
            day: {
                stock: {key: value for key, value in row.items()
                        if not (key == "good" and number < 5)}
                for number, (stock, row) in enumerate(rows.items())
            }
            for day, rows in features.items()
        }
        screening = self._screen(gaps, returns, (ReferenceAlpha(name="good", columns=("good",)),))
        alone = self._screen(gaps, returns)
        assert screening.candidates == alone.candidates
        (reference,) = screening.references
        assert reference.correlations is not None
        assert reference.correlations["copy"] == pytest.approx(1.0)

    def test_pair_reference(self) -> None:
        """쌍인 풀 알파는 부모 둘로 같은 네 토막의 선을 맞춰 값을 낸다."""
        features, returns = _world(days=80)
        screening = self._screen(
            features, returns,
            (ReferenceAlpha(name="old_pair", columns=("copy", "noise"),
                            form=PairForm.TARGET_DISTANCE),),
            make_pairs=True,
        )
        (reference,) = screening.references
        assert reference.correlations is not None
        key = "pair_target_distance_copy_vs_noise"
        assert reference.correlations[key] == pytest.approx(1.0)
        assert key not in weak_pool(screening, 10)

    def test_uncomputable_reference_is_recorded(self) -> None:
        features, returns = _world()
        screening = self._screen(
            features, returns, (ReferenceAlpha(name="gone", columns=("absent",)),)
        )
        (reference,) = screening.references
        assert not reference.is_computed
        assert reference.correlations is None and reference.day_count == 0
        assert weak_pool(screening, 10) == weak_pool(self._screen(features, returns), 10)

    def test_rejects(self) -> None:
        with pytest.raises(ValueError):
            ReferenceAlpha(name="x", columns=("a",), form=PairForm.PREDICTION_GAP)
        with pytest.raises(ValueError):
            ReferenceAlpha(name="x", columns=("a", "b"))
        with pytest.raises(ValueError):
            ReferenceAlpha(name="x", columns=("a", "a"), form=PairForm.PREDICTION_GAP)
        with pytest.raises(TypeError):
            ReferenceAlpha(name="x", columns="a")  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            ReferenceAlpha(name="", columns=("a",))
        features, returns = _world(days=40)
        with pytest.raises(ValueError):
            self._screen(features, returns, (ReferenceAlpha(name="x", columns=("good",)),
                                             ReferenceAlpha(name="x", columns=("noise",))))
        with pytest.raises(TypeError):
            self._screen(features, returns, ("good",))
