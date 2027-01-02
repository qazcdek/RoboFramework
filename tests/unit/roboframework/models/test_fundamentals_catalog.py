"""분기 재무 통계량의 계열 fundamentals: 막음, 숙제, 실험의 자료, 자동 검사.

@doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
"""

import dataclasses
import json
from typing import Any

import pytest

import roboframework.features.fundamental_inputs as inputs
from roboframework.features import DataKind, PartKind, find_part
from roboframework.models import (
    alpha_catalog,
    check_part,
    experiment_from_json,
    fundamentals_catalog,
    new_data_catalog,
    propose_alphas,
)
from roboframework.models.homework import FUNDAMENTALS

_SOURCES = {"public_list": 1.0, "variation": 0.0}


class TestFundamentalsCatalog:
    """다섯이 모두 막혀 있고, 막으면 숙제와 실험이 쓰지 못하며, 풀면 쓸 수 있다.

    @doc: knowledge/semantic/design/Features.md#128-부품과-받는-입력
    """

    def test_five_blocked(self) -> None:
        catalog = fundamentals_catalog()
        assert [item.choice.params["name"] for item in catalog] == ["p1", "p2", "e1", "e2", "g1"]
        assert all(item.blocked and item.source == FUNDAMENTALS for item in catalog)
        assert all(item.choice.name == "fundamental" for item in catalog)

    def test_other_catalogs_are_unchanged(self) -> None:
        assert all(item.choice.name == "formula" for item in (*alpha_catalog(), *new_data_catalog()))
        assert len(new_data_catalog()) == 13

    def test_homework_skips_while_blocked(self) -> None:
        proposed = propose_alphas(
            fundamentals_catalog(), set(), [], count=5, sources=_SOURCES, level=1, horizon_days=20, seed=1
        )
        assert proposed == ()

    def test_homework_takes_them_once_unblocked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        open_catalog = [dataclasses.replace(item, blocked=False) for item in fundamentals_catalog()]
        # 자료가 아직이면 부품의 검사가 거절해 내지 않는다.
        assert propose_alphas(open_catalog, set(), [], count=5, sources=_SOURCES, level=1, horizon_days=20, seed=1) == ()
        monkeypatch.setattr(inputs, "FUNDAMENTALS_BLOCKED", None)
        proposed = propose_alphas(open_catalog, set(), [], count=5, sources=_SOURCES, level=1, horizon_days=20, seed=1)
        assert [item.choice.params["name"] for item in proposed] == ["p1", "p2", "e1", "e2", "g1"]
        assert {item.origin for item in proposed} == {"public_list"}

    def test_experiment_rejects_while_blocked(self, experiment_document: dict[str, Any]) -> None:
        document = dict(
            experiment_document,
            features=[*experiment_document["features"], {"name": "fundamental", "params": {"name": "p1"}}],
        )
        with pytest.raises(ValueError, match="blocked until the data is filled"):
            experiment_from_json(json.dumps(document))

    def test_experiment_declares_data(
        self, experiment_document: dict[str, Any], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(inputs, "FUNDAMENTALS_BLOCKED", None)
        document = dict(
            experiment_document,
            features=[*experiment_document["features"], {"name": "fundamental", "params": {"name": "e1"}}],
        )
        experiment = experiment_from_json(json.dumps(document))
        assert experiment.data == {DataKind.DAILY_BARS, DataKind.RISK_FREE_RATE, DataKind.QUARTERLY_FINANCIALS}
        assert experiment.external_inputs == ("fundamental_e1_denominator", "fundamental_e1_numerator")
        assert experiment.uses_external_data

    def test_part_checks_pass_once_unblocked(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(inputs, "FUNDAMENTALS_BLOCKED", None)
        check_part(find_part(PartKind.FEATURE, "fundamental"), [{"name": name} for name in ("p1", "p2", "e1", "e2", "g1")])
