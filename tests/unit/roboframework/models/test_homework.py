"""숙제의 후보 만들기: 카탈로그, 알파 후보, 모델 변형.

@doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
@doc: knowledge/semantic/design/Models.md#1311-숙제의-모델-변형
"""

import json
from typing import Any

import pytest

from roboframework.experiments.screening import feature_key
from roboframework.features import PartChoice
from roboframework.features.formula_text import parse_formula
from roboframework.models import (
    Experiment,
    PastAlpha,
    alpha_catalog,
    alpha_key,
    experiment_from_json,
    propose_alphas,
    propose_variants,
)

SOURCES = {"public_list": 0.5, "variation": 0.5}
KINDS = {"hyperparameter": 0.4, "features": 0.3, "training": 0.2, "architecture": 0.1}
ARCHITECTURES = ["rank_linear_with_average", "boosted_trees", "small_cnn"]
TREES = {
    "depth": 2, "feature_share": 0.8, "l2": 1.0, "learning_rate": 0.03,
    "max_trees": 200, "min_rows_per_leaf": 1000, "row_share": 0.7,
}


def _past(count: int = 6, t: float = 2.0) -> list[PastAlpha]:
    return [PastAlpha(choice=item.choice, t=t + number) for number, item in enumerate(alpha_catalog()[:count])]


def _screened(past: list[PastAlpha]) -> set[str]:
    return {alpha_key(item.choice, 20) for item in past}


class TestCatalog:
    """alpha_catalog: 공개 목록을 옮긴 고정 목록.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """

    def test_parses_and_fits_the_limit(self) -> None:
        catalog = alpha_catalog()
        assert [item.priority for item in catalog] == sorted(item.priority for item in catalog)
        assert len({item.name for item in catalog}) == len(catalog)
        assert len(catalog) == 21
        for item in catalog:
            formula = parse_formula(item.choice.params["text"])
            assert formula.text == item.choice.params["text"]
            assert formula.window + 20 <= 210
        assert [item.name for item in catalog[:2]] == ["lottery_max", "overnight_return"]

    def test_key_matches_the_screening_journal(self) -> None:
        for item in alpha_catalog():
            assert alpha_key(item.choice, 20) == feature_key(item.choice, 20)


class TestProposeAlphas:
    """propose_alphas: 단계 1~3의 알파 후보.

    @doc: knowledge/semantic/design/Models.md#1310-숙제의-알파-후보
    """

    @pytest.mark.parametrize("level", [1, 2, 3])
    def test_same_seed_same_result(self, level: int) -> None:
        past = _past()
        arguments: dict[str, Any] = dict(
            count=8, sources=SOURCES, level=level, horizon_days=20, seed="w03"
        )
        first = propose_alphas(alpha_catalog(), _screened(past), past, **arguments)
        assert first == propose_alphas(alpha_catalog(), _screened(past), past, **arguments)
        assert len(first) == 8

    def test_public_list_first_by_priority(self) -> None:
        proposed = propose_alphas(
            alpha_catalog(), set(), [], count=3, sources=SOURCES, level=1, horizon_days=20, seed=1
        )
        assert [item.origin for item in proposed] == ["public_list"] * 3
        assert [item.choice for item in proposed] == [item.choice for item in alpha_catalog()[:3]]
        assert all(item.parents == () and item.level == 1 for item in proposed)

    def test_skips_screened_and_repeated_keys(self) -> None:
        past = _past()
        screened = _screened(past)
        proposed = propose_alphas(
            alpha_catalog(), screened, past, count=12, sources=SOURCES, level=1,
            horizon_days=20, seed=2,
        )
        keys = [alpha_key(item.choice, 20) for item in proposed]
        assert len(set(keys)) == len(keys)
        assert not set(keys) & screened

    def test_respects_the_limit(self) -> None:
        past = _past()
        proposed = propose_alphas(
            alpha_catalog(), _screened(past), past, count=20, sources=SOURCES, level=2,
            horizon_days=20, seed=4, limit_days=100,
        )
        assert proposed
        for item in proposed:
            assert parse_formula(item.choice.params["text"]).window + 20 <= 100

    def test_variation_changes_one_thing(self) -> None:
        past = _past()
        proposed = propose_alphas(
            alpha_catalog(), _screened(past), past, count=6,
            sources={"public_list": 0.0, "variation": 1.0}, level=1, horizon_days=20, seed=5,
        )
        assert {item.origin for item in proposed} == {"variation"}
        for item in proposed:
            assert len(item.parents) == 1 and item.parents[0] in [p.choice for p in past]
            assert ";" not in item.change

    def test_ema_period_is_varied(self) -> None:
        # ema도 기간 연산자다(13.10): 기간만 다른 식이 변형으로 나온다.
        past = [PastAlpha(choice=PartChoice("formula", {"text": "rank(ema(close, 10))"}), t=3.0)]
        proposed = propose_alphas(
            [], _screened(past), past, count=4,
            sources={"public_list": 0.0, "variation": 1.0}, level=1, horizon_days=20, seed=1,
        )
        changes = {item.change for item in proposed}
        assert changes & {f"window ema 10->{days}" for days in (5, 7, 15, 20)}

    def test_level_two_uses_new_operators_for_half(self) -> None:
        past = _past()
        proposed = propose_alphas(
            alpha_catalog(), _screened(past), past, count=6, sources=SOURCES, level=2,
            horizon_days=20, seed=6,
        )
        wide = [item for item in proposed if item.level == 2]
        assert len(wide) == 3
        for item in wide:
            assert item.origin == "variation"
            assert ";" in item.change
            assert "decay_linear" in item.change or "stddev" in item.change

    def test_level_three_combines_two(self) -> None:
        past = _past()
        proposed = propose_alphas(
            alpha_catalog(), _screened(past), past, count=6, sources=SOURCES, level=3,
            horizon_days=20, seed=7,
        )
        combined = [item for item in proposed if item.origin == "combination"]
        assert len(combined) == 3
        for item in combined:
            assert len(item.parents) == 2 and item.parents[0] != item.parents[1]
            assert item.level == 3

    def test_level_three_avoids_overlapping_pairs(self) -> None:
        from roboframework.features import PartKind, find_part

        past = _past(2)
        columns = [find_part(PartKind.FEATURE, "formula").column(p.choice.params) for p in past]
        proposed = propose_alphas(
            alpha_catalog(), _screened(past), past, count=4, sources=SOURCES, level=3,
            horizon_days=20, seed=8, overlaps={frozenset(columns): 0.9},
        )
        assert not [item for item in proposed if item.origin == "combination"]

    def test_fills_from_the_other_source(self) -> None:
        proposed = propose_alphas(
            alpha_catalog(), set(), [], count=4,
            sources={"public_list": 0.0, "variation": 1.0}, level=1, horizon_days=20, seed=9,
        )
        assert [item.origin for item in proposed] == ["public_list"] * 4

    @pytest.mark.parametrize(
        "changes",
        [{"level": 4}, {"count": 0}, {"sources": {"public_list": -1.0}}, {"sources": {"other": 1.0}}],
    )
    def test_rejects(self, changes: dict[str, Any]) -> None:
        arguments: dict[str, Any] = dict(
            count=3, sources=SOURCES, level=1, horizon_days=20, seed=1
        ) | changes
        with pytest.raises(ValueError):
            propose_alphas(alpha_catalog(), set(), [], **arguments)


@pytest.fixture
def base(experiment_document: dict[str, Any]) -> Experiment:
    """부스팅 트리를 쓰는 바탕 실험.

    @doc: knowledge/semantic/design/Models.md#1311-숙제의-모델-변형
    """
    experiment_document["architecture"] = {"name": "boosted_trees", "params": TREES}
    return experiment_from_json(json.dumps(experiment_document))


class TestProposeVariants:
    """propose_variants: 6절의 모델 변형.

    @doc: knowledge/semantic/design/Models.md#1311-숙제의-모델-변형
    """

    EXTRA = [PartChoice("formula", {"text": "-ts_max(returns, 20)"})]

    def _variants(self, base: Experiment, **changes: Any):  # type: ignore[no-untyped-def]
        arguments: dict[str, Any] = dict(
            count=6, width="small", kinds=KINDS, architectures=ARCHITECTURES,
            extra_features=self.EXTRA, seed="ab12", known_ids=set(),
        ) | changes
        return propose_variants(base, **arguments)

    def test_same_seed_same_result(self, base: Experiment) -> None:
        first = self._variants(base)
        assert [v.experiment.id for v in first] == [v.experiment.id for v in self._variants(base)]
        assert len(first) == 6
        assert len({v.experiment.id for v in first}) == 6
        assert base.id not in {v.experiment.id for v in first}

    def test_small_changes_one_place(self, base: Experiment) -> None:
        for variant in self._variants(base):
            assert variant.kind != "architecture"
            assert variant.width == "small"
            assert len(variant.change) == 1
            assert variant.experiment.target == base.target

    def test_wide_changes_more(self, base: Experiment) -> None:
        variants = self._variants(base, width="wide", count=8, seed="cd34")
        assert any(len(v.change) >= 2 for v in variants if v.kind != "architecture")

    def test_architecture_switch(self, base: Experiment) -> None:
        variants = self._variants(
            base, width="wide", kinds={"architecture": 1.0}, count=1, seed=1
        )
        assert len(variants) == 1
        assert variants[0].experiment.architecture.name == "rank_linear_with_average"
        assert variants[0].change["architecture"] == ["boosted_trees", "rank_linear_with_average"]

    def test_known_ids_are_skipped(self, base: Experiment) -> None:
        first = self._variants(base, count=3)
        known = {v.experiment.id for v in first}
        again = self._variants(base, count=3, known_ids=known)
        assert not known & {v.experiment.id for v in again}

    def test_kinds(self, base: Experiment) -> None:
        for kind in ("hyperparameter", "features", "training"):
            variants = self._variants(base, kinds={kind: 1.0}, count=3, seed=kind)
            assert {v.kind for v in variants} == {kind}

    def test_rejects(self, base: Experiment) -> None:
        with pytest.raises(ValueError):
            self._variants(base, width="medium")
        with pytest.raises(ValueError):
            self._variants(base, kinds={"architecture": 1.0})
        with pytest.raises(TypeError):
            propose_variants(
                "base", count=1, width="small", kinds=KINDS,  # type: ignore[arg-type]
                architectures=ARCHITECTURES, extra_features=[], seed=1, known_ids=set(),
            )
